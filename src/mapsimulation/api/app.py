"""The HTTP API (JSON). Everything lives under ``/api``; see ``create_app``.

Conventions: project names are slugs (validated, the only thing that ever becomes a path);
requests are size-limited; each mutating call loads the project, changes it and saves it while
holding that project's lock; domain errors map to 400 (bad request), 404 (no such project or
event), 409 (conflicts with the current state: name taken, edit contradicts history, layout
changed) and 413 (too large).
"""

import json
import math
from collections.abc import Awaitable, Callable
from dataclasses import replace
from io import BytesIO
from pathlib import Path
from typing import Annotated, Any, Literal

import numpy as np
from fastapi import APIRouter, FastAPI, File, Form, Query, Request, UploadFile
from fastapi import Path as PathParam
from fastapi.responses import JSONResponse, Response
from fastapi.staticfiles import StaticFiles
from PIL import Image
from pydantic import BaseModel, TypeAdapter, ValidationError

from mapsimulation.api.store import (
    SLUG_PATTERN,
    ExistsError,
    NotFoundError,
    ProjectStore,
)
from mapsimulation.edit import (
    EditConflictError,
    EditResult,
    delete_event,
    edit_event,
    insert_event,
    new_event_id,
    reroll,
    warnings_in,
)
from mapsimulation.history import people_log, render_events
from mapsimulation.mapgrid import Terrain
from mapsimulation.model import (
    Event,
    EventKind,
    People,
    ProjectConfig,
    RegionName,
    TerrainOverride,
)
from mapsimulation.project import Project, ProjectError
from mapsimulation.sim.run import fill_peoples, simulate_project
from mapsimulation.sim.state import InvalidEventError, SimContext, replay
from mapsimulation.storage import MAX_MAP_BYTES

Slug = Annotated[str, PathParam(pattern=SLUG_PATTERN)]
Mode = Literal["record", "resimulate"]

WEB_DIR = Path(__file__).resolve().parent.parent / "web"
MAX_JSON_BODY = 5 * 1024 * 1024
MAX_UPLOAD_BODY = MAX_MAP_BYTES + 1024 * 1024  # the file plus its form fields
TERRAIN_CHARS = {
    Terrain.WATER: "~",
    Terrain.PLAINS: ".",
    Terrain.FOREST: "f",
    Terrain.MOUNTAIN: "^",
    Terrain.DESERT: ":",
    Terrain.SNOW: "*",
}
MEDIA_TYPES = {
    "PNG": "image/png",
    "JPEG": "image/jpeg",
    "WEBP": "image/webp",
    "GIF": "image/gif",
    "BMP": "image/bmp",
}


# ---- request bodies (plain JSON; domain objects are built and validated from them) ---------------


class Corrections(BaseModel):
    corrections: list[dict[str, Any]]
    discard_history: bool = False


class ConfigBody(BaseModel):
    config: dict[str, Any]
    discard_history: bool = False


class FillBody(BaseModel):
    count: int


class NameBody(BaseModel):
    name: str


class CellNameBody(BaseModel):
    x: int
    y: int
    name: str


class HomelandBody(BaseModel):
    region: int


class EditBody(BaseModel):
    patch: dict[str, Any]
    mode: Mode | None = None


class RerollBody(BaseModel):
    from_time: float
    variant: int = 0


# ---- helpers --------------------


def parse[T](kind: type[T], data: object) -> T:
    """Build a strict domain object from decoded JSON (lists become tuples, names become enums)."""
    try:
        return TypeAdapter(kind).validate_json(json.dumps(data))
    except (ValidationError, ValueError, TypeError) as exc:
        detail = _short(exc) if isinstance(exc, ValidationError) else str(exc)
        raise ProjectError(detail) from exc


def dump(value: object, kind: type[Any]) -> Any:
    adapter: TypeAdapter[Any] = TypeAdapter(kind)
    return adapter.dump_python(value, mode="json")  # pyright: ignore[reportArgumentType]


def _short(exc: ValidationError) -> str:
    errors = exc.errors(include_input=False, include_url=False, include_context=False)
    return "; ".join(f"{'.'.join(str(p) for p in e['loc'])}: {e['msg']}" for e in errors[:4])


def summary(slug: str, project: Project) -> dict[str, Any]:
    regions = project.region_map()
    return {
        "slug": slug,
        "name": project.config.name,
        "config": dump(project.config, ProjectConfig),
        "peoples": [dump(p, People) for p in project.peoples],
        "event_count": len(project.events),
        "width": regions.width,
        "height": regions.height,
        "region_count": len(regions.regions),
        "layout_status": project.layout_status(),
        "warnings": [_warning(w) for w in warnings_in(project)],
    }


def _warning(w: Any) -> dict[str, Any]:
    return {
        "event_id": w.event_id,
        "kind": w.kind.value,
        "time": w.time,
        "reason": w.reason,
        "note_id": w.note_id,
    }


def event_view(event: Event, text: str) -> dict[str, Any]:
    view = dump(event, Event)
    view["rendered"] = text
    return view


def media_type(data: bytes) -> str:
    with Image.open(BytesIO(data)) as img:
        return MEDIA_TYPES.get(img.format or "", "application/octet-stream")


def rle(labels: np.ndarray) -> list[list[int]]:
    """Run-length encode a label grid (row-major) as [[value, count], ...]."""
    flat = labels.ravel()
    if flat.size == 0:
        return []
    change = np.flatnonzero(np.diff(flat)) + 1
    starts = np.concatenate(([0], change))
    counts = np.diff(np.concatenate((starts, [flat.size])))
    return [[int(flat[s]), int(c)] for s, c in zip(starts, counts, strict=True)]


# ---- the app --------------------


def create_app(root: Path) -> FastAPI:
    """Build the API with its projects stored under ``root``."""
    store = ProjectStore(root)
    app = FastAPI(title="mapSimulation", docs_url="/api/docs", openapi_url="/api/openapi.json")
    router = APIRouter(prefix="/api")

    @app.middleware("http")
    async def limit_body(
        request: Request, call_next: Callable[[Request], Awaitable[Response]]
    ) -> Response:
        if request.method in {"POST", "PUT", "PATCH"}:
            length = request.headers.get("content-length")
            if length is None:
                return JSONResponse({"detail": "Content-Length is required"}, status_code=411)
            is_upload = request.method == "POST" and request.url.path == "/api/projects"
            limit = MAX_UPLOAD_BODY if is_upload else MAX_JSON_BODY
            if not length.isdigit() or int(length) > limit:
                return JSONResponse({"detail": "request body too large"}, status_code=413)
        response = await call_next(request)
        response.headers["X-Content-Type-Options"] = "nosniff"
        return response

    @app.exception_handler(NotFoundError)
    def not_found(request: Request, exc: NotFoundError) -> JSONResponse:
        return JSONResponse({"detail": f"no such project: {exc}"}, status_code=404)

    @app.exception_handler(ExistsError)
    def exists(request: Request, exc: ExistsError) -> JSONResponse:
        return JSONResponse({"detail": str(exc)}, status_code=409)

    @app.exception_handler(EditConflictError)
    def conflict(request: Request, exc: EditConflictError) -> JSONResponse:
        return JSONResponse({"detail": str(exc)}, status_code=409)

    @app.exception_handler(ProjectError)
    def bad_request(request: Request, exc: ProjectError) -> JSONResponse:
        status = 404 if str(exc).startswith("no event with id") else 400
        return JSONResponse({"detail": str(exc)}, status_code=status)

    def mutate(slug: str, change: Callable[[Project], Project | EditResult]) -> dict[str, Any]:
        """Load, change and save one project under its lock; return the new summary."""
        with store.lock(slug):
            result = change(store.load(slug))
            project, warnings = (
                (result.project, result.warnings)
                if isinstance(result, EditResult)
                else (result, ())
            )
            store.save(slug, project)
            body = summary(slug, project)
            body["edit_warnings"] = [_warning(w) for w in warnings]
            return body

    @router.get("/health")
    def health() -> dict[str, str]:
        return {"status": "ok"}

    # ---- projects --------------------

    @router.get("/projects")
    def list_projects() -> list[dict[str, str]]:
        return [{"slug": s, "name": n} for s, n in store.names()]

    @router.post("/projects", status_code=201)
    def create_project(
        slug: Annotated[str, Form(pattern=SLUG_PATTERN)],
        name: Annotated[str, Form()],
        map: Annotated[UploadFile, File()],
        seed: Annotated[int, Form()] = 0,
        target_cells_per_region: Annotated[int, Form()] = 64,
    ) -> dict[str, Any]:
        data = map.file.read(MAX_MAP_BYTES + 1)
        if len(data) > MAX_MAP_BYTES:
            return JSONResponse({"detail": "map image is too large"}, status_code=413)  # type: ignore[return-value]
        config = parse(
            ProjectConfig,
            {"name": name, "seed": seed, "target_cells_per_region": target_cells_per_region},
        )
        project = Project(config=config, map_bytes=data)
        project.terrain_grid()  # decodes and validates the image (ProjectError -> 400)
        with store.lock(slug):
            store.create(slug, project)
        return summary(slug, project)

    @router.get("/projects/{slug}")
    def get_project(slug: Slug) -> dict[str, Any]:
        return summary(slug, store.load(slug))

    @router.delete("/projects/{slug}", status_code=204)
    def delete_project(slug: Slug, confirm: Annotated[str, Query()] = "") -> Response:
        if confirm != slug:
            msg = "pass confirm=<project name> to delete a project"
            raise ProjectError(msg)
        with store.lock(slug):
            store.delete(slug)
        return Response(status_code=204)

    @router.get("/projects/{slug}/map")
    def get_map(slug: Slug) -> Response:
        data = store.load(slug).map_bytes
        return Response(content=data, media_type=media_type(data))

    # ---- terrain, regions, names --------------------

    @router.get("/projects/{slug}/terrain")
    def get_terrain(slug: Slug) -> dict[str, Any]:
        grid = store.load(slug).terrain_grid()
        rows = ["".join(TERRAIN_CHARS[Terrain(int(v))] for v in row) for row in grid.cells]
        return {
            "width": grid.width,
            "height": grid.height,
            "legend": {c: t.name.lower() for t, c in TERRAIN_CHARS.items()},
            "rows": rows,
        }

    @router.put("/projects/{slug}/terrain-corrections")
    def put_corrections(slug: Slug, body: Corrections) -> dict[str, Any]:
        overrides = tuple(parse(TerrainOverride, c) for c in body.corrections)
        return mutate(
            slug,
            lambda p: p.modified(
                config=replace(p.config, terrain_overrides=overrides),
                discard_history=body.discard_history,
            ),
        )

    @router.get("/projects/{slug}/regions")
    def get_regions(slug: Slug) -> dict[str, Any]:
        project = store.load(slug)
        regions = project.region_map()
        names = project.region_names()
        return {
            "width": regions.width,
            "height": regions.height,
            "labels_rle": rle(regions.labels),
            "regions": [
                {
                    "id": r.id,
                    "name": names[r.id],
                    "landmass": r.landmass,
                    "cells": r.cell_count,
                    "centroid": list(r.centroid),
                    "dominant_terrain": r.dominant_terrain.name.lower(),
                    "coastal": r.coastal,
                    "neighbors": sorted(regions.neighbors[r.id]),
                }
                for r in regions.regions
            ],
            "orphaned_names": [dump(o, RegionName) for o in project.orphaned_region_names()],
        }

    @router.put("/projects/{slug}/region-names")
    def name_region_at(slug: Slug, body: CellNameBody) -> dict[str, Any]:
        return mutate(slug, lambda p: p.rename_region_at(body.x, body.y, body.name))

    @router.delete("/projects/{slug}/region-names")
    def reset_region_at(slug: Slug, x: int, y: int) -> dict[str, Any]:
        return mutate(slug, lambda p: p.reset_region_name_at(x, y))

    @router.put("/projects/{slug}/config")
    def put_config(slug: Slug, body: ConfigBody) -> dict[str, Any]:
        config = parse(ProjectConfig, body.config)
        return mutate(
            slug, lambda p: p.modified(config=config, discard_history=body.discard_history)
        )

    # ---- peoples --------------------

    @router.post("/projects/{slug}/peoples", status_code=201)
    def add_people(slug: Slug, body: dict[str, Any]) -> dict[str, Any]:
        people = parse(People, {k: v for k, v in body.items() if k != "home_region"})
        home = body.get("home_region")

        def change(p: Project) -> Project:
            added = replace(p, peoples=(*p.peoples, people))
            return added if home is None else added.choose_homeland(people.id, int(home))

        return mutate(slug, change)

    @router.post("/projects/{slug}/peoples/fill")
    def fill(slug: Slug, body: FillBody) -> dict[str, Any]:
        return mutate(slug, lambda p: fill_peoples(p, body.count))

    @router.patch("/projects/{slug}/peoples/{people_id}")
    def patch_people(slug: Slug, people_id: str, body: dict[str, Any]) -> dict[str, Any]:
        allowed = {"name", "color", "aggression", "expansionism", "diplomacy"}
        if set(body) - allowed:
            msg = f"editable fields: {sorted(allowed)}"
            raise ProjectError(msg)

        def change(p: Project) -> Project:
            current = next((x for x in p.peoples if x.id == people_id), None)
            if current is None:
                msg = f"unknown people {people_id!r}"
                raise ProjectError(msg)
            try:
                updated = replace(current, **body)
            except (ValidationError, ValueError, TypeError) as exc:
                raise ProjectError(str(exc)[:300]) from exc
            return replace(p, peoples=tuple(updated if x.id == people_id else x for x in p.peoples))

        return mutate(slug, change)

    @router.delete("/projects/{slug}/peoples/{people_id}")
    def remove_people(slug: Slug, people_id: str) -> dict[str, Any]:
        return mutate(
            slug, lambda p: replace(p, peoples=tuple(x for x in p.peoples if x.id != people_id))
        )

    @router.put("/projects/{slug}/peoples/{people_id}/homeland")
    def set_homeland(slug: Slug, people_id: str, body: HomelandBody) -> dict[str, Any]:
        return mutate(slug, lambda p: p.choose_homeland(people_id, body.region))

    # ---- simulation and history --------------------

    @router.post("/projects/{slug}/simulate")
    def simulate(slug: Slug) -> dict[str, Any]:
        return mutate(slug, simulate_project)

    @router.delete("/projects/{slug}/history")
    def clear_history(slug: Slug) -> dict[str, Any]:
        return mutate(slug, lambda p: p.clear_history())

    @router.get("/projects/{slug}/state")
    def world_state(slug: Slug, time: float | None = None) -> dict[str, Any]:
        """The world as it stood at ``time`` (default: the end): owners, populations, relations."""
        project = store.load(slug)
        at = project.config.end_year if time is None else time
        if not math.isfinite(at):
            msg = "time must be a finite number"
            raise ProjectError(msg)
        ctx = SimContext(
            project.region_map(), {p.id: p for p in project.peoples}, project.config.sim
        )
        try:
            state = replay(
                ctx,
                [e for e in project.ordered_events() if e.time <= at],
                project.config.start_year,
            )
        except InvalidEventError as exc:
            msg = f"the history does not replay cleanly: {exc}"
            raise ProjectError(msg) from exc
        peoples = {
            pid: {
                "alive": s.alive,
                "population": round(state.population_at(pid, at), 1),
                "regions": len(state.regions_of.get(pid, ())),
            }
            for pid, s in sorted(state.peoples.items())
        }

        def pairs(keys: Any) -> list[list[str]]:
            return sorted(sorted(k) for k in keys)

        return {
            "time": at,
            "owners": state.owner,
            "peoples": peoples,
            "wars": [
                {"aggressor": w.aggressor, "defender": w.defender, "since": w.started}
                for w in state.wars.values()
            ],
            "alliances": pairs(state.alliances),
            "trade": pairs(state.trade),
        }

    @router.get("/projects/{slug}/events")
    def list_events(
        slug: Slug,
        people: str | None = None,
        kind: EventKind | None = None,
        start: float | None = None,
        end: float | None = None,
        offset: Annotated[int, Query(ge=0)] = 0,
        limit: Annotated[int, Query(ge=1, le=1000)] = 200,
    ) -> dict[str, Any]:
        project = store.load(slug)
        chosen = [
            e
            for e in project.ordered_events()
            if (people is None or people in e.actors)
            and (kind is None or e.kind == kind)
            and (start is None or e.time >= start)
            and (end is None or e.time <= end)
        ]
        page = chosen[offset : offset + limit]
        texts = render_events(project, page)
        return {
            "total": len(chosen),
            "offset": offset,
            "events": [event_view(e, t) for e, t in zip(page, texts, strict=True)],
        }

    @router.get("/projects/{slug}/peoples/{people_id}/log")
    def people_history(slug: Slug, people_id: str) -> dict[str, Any]:
        project = store.load(slug)
        if people_id not in {p.id for p in project.peoples}:
            raise NotFoundError(people_id)
        log = people_log(project.events, people_id)
        texts = render_events(project, log)
        return {
            "people": people_id,
            "events": [event_view(e, t) for e, t in zip(log, texts, strict=True)],
        }

    # ---- editing history --------------------

    @router.patch("/projects/{slug}/events/{event_id}")
    def patch_event(slug: Slug, event_id: str, body: EditBody) -> dict[str, Any]:
        return mutate(slug, lambda p: edit_event(p, event_id, body.patch, mode=body.mode))

    @router.delete("/projects/{slug}/events/{event_id}")
    def remove_event(slug: Slug, event_id: str, mode: Mode = "resimulate") -> dict[str, Any]:
        return mutate(slug, lambda p: delete_event(p, event_id, mode=mode))

    @router.post("/projects/{slug}/events", status_code=201)
    def add_event(slug: Slug, body: dict[str, Any], mode: Mode = "resimulate") -> dict[str, Any]:
        def change(p: Project) -> EditResult:
            data = {
                "time": body.get("time"),
                "kind": body.get("kind"),
                "actors": body.get("actors", []),
                "region": body.get("region"),
                "text": body.get("text", ""),
                "payload": body.get("payload", {}),
                "id": body.get("id") or new_event_id(p),
            }
            event = parse(Event, data)
            return insert_event(p, event, mode=mode)

        return mutate(slug, change)

    @router.post("/projects/{slug}/reroll")
    def reroll_future(slug: Slug, body: RerollBody) -> dict[str, Any]:
        return mutate(slug, lambda p: reroll(p, body.from_time, variant=body.variant))

    app.include_router(router)
    # The browser UI (plain files, no build step) is served from the same origin as the API.
    app.mount("/", StaticFiles(directory=WEB_DIR, html=True), name="web")
    return app
