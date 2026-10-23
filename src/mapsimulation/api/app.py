"""The HTTP API (JSON). Everything lives under ``/api``; see ``create_app``.

Conventions: project names are slugs (validated, the only thing that ever becomes a path);
requests are size-limited; each mutating call loads the project, changes it and saves it while
holding that project's lock; domain errors map to 400 (bad request), 404 (no such project or
event), 409 (conflicts with the current state: name taken, edit contradicts history, layout
changed) and 413 (too large).
"""

import hashlib
import hmac
import json
import math
import threading
from collections import OrderedDict
from collections.abc import Callable, Mapping
from contextlib import ExitStack
from dataclasses import replace
from io import BytesIO
from pathlib import Path
from typing import Annotated, Any, Literal

import numpy as np
from fastapi import APIRouter, FastAPI, File, Form, Query, Request, UploadFile
from fastapi import Path as PathParam
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse, Response
from fastapi.staticfiles import StaticFiles
from PIL import Image
from pydantic import BaseModel, Field, TypeAdapter, ValidationError
from starlette.middleware.trustedhost import TrustedHostMiddleware
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from mapsimulation.api.store import (
    SLUG_PATTERN,
    BusyError,
    ExistsError,
    NotFoundError,
    OverloadedError,
    ProjectStore,
)
from mapsimulation.compare import timeline_stats
from mapsimulation.edit import (
    EditConflictError,
    EditResult,
    delete_event,
    edit_born_people,
    edit_event,
    insert_event,
    new_event_id,
    rename_lore,
    reroll,
    warnings_in,
)
from mapsimulation.hand import order_event
from mapsimulation.history import (
    era_views,
    event_regions,
    export_markdown,
    key_events,
    markdown_to_html,
    people_log,
    render_events,
    render_text,
    touches_region,
)
from mapsimulation.lore import (
    CAUSE_PHRASES,
    culture_history,
    epithet_of,
    faith_history,
    myths_of,
    places_founded,
    rulers_of,
    wars_of,
)
from mapsimulation.mapgen import (
    DEFAULT_DIMENSION,
    MAX_DIMENSION,
    MIN_DIMENSION,
    Template,
    generate_terrain,
    grid_to_png,
)
from mapsimulation.mapgrid import (
    DEFAULT_MAX_DIMENSION,
    MapImageError,
    Terrain,
    TerrainGrid,
    suggest_palette,
)
from mapsimulation.model import (
    TRAIT_FIELDS,
    Event,
    EventKind,
    People,
    ProjectConfig,
    RegionName,
    TerrainOverride,
    scaled_sea,
)
from mapsimulation.project import EventNotFoundError, Project, ProjectError, short_error
from mapsimulation.regions import LAYOUT_RIVERS
from mapsimulation.relations import Relation, relations
from mapsimulation.sim.run import MAX_PEOPLES, fill_peoples, simulate_project
from mapsimulation.sim.state import (
    InvalidEventError,
    Place,
    SimContext,
    WorldState,
    region_value,
    replay,
)
from mapsimulation.stamps import MAX_POINTS, MAX_SIZE, MIN_SIZE, StampError, StampKind, stamp_cells
from mapsimulation.storage import MAX_MAP_BYTES
from mapsimulation.traits import temperament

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


Seed = Annotated[int, Field(ge=0, lt=2**63)]
Dimension = Annotated[int, Field(ge=MIN_DIMENSION, le=MAX_DIMENSION)]


class TemplateBody(BaseModel):
    template: Template
    width: Dimension = DEFAULT_DIMENSION
    height: Dimension = DEFAULT_DIMENSION
    seed: Seed = 0


class StampBody(BaseModel):
    kind: StampKind
    points: Annotated[list[tuple[int, int]], Field(min_length=1, max_length=MAX_POINTS)]
    size: Annotated[int, Field(ge=MIN_SIZE, le=MAX_SIZE)]
    seed: Seed = 0


class ConfigBody(BaseModel):
    config: dict[str, Any]
    discard_history: bool = False


class ReadingBody(BaseModel):
    """How to read a project's picture: cells across its longest side, and the palette."""

    detail: Annotated[int, Field(ge=16, le=1024)]
    palette: dict[str, str] = {}
    keep_rivers: bool = False


class FillBody(BaseModel):
    count: Annotated[int, Field(ge=0, le=MAX_PEOPLES)]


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


class RenameBody(BaseModel):
    kind: Literal["war", "faith", "culture", "place"]
    id: Annotated[str, Field(min_length=1, max_length=200)]
    name: Annotated[str, Field(min_length=1, max_length=200)]


class CompareBody(BaseModel):
    variant: Annotated[int, Field(ge=-(10**9), le=10**9)]


class VariantBody(BaseModel):
    """A future re-rolled from ``from_time`` (``variant``), viewed at ``time`` (default end)."""

    from_time: Annotated[float, Field(ge=-1e12, le=1e12, allow_inf_nan=False)]
    variant: Annotated[int, Field(ge=-(10**9), le=10**9)]
    time: Annotated[float, Field(ge=-1e12, le=1e12, allow_inf_nan=False)] | None = None


class HandBody(BaseModel):
    """An order from the DM's hand (see ``hand.order_event``)."""

    order: Annotated[str, Field(max_length=40)]
    time: Annotated[float, Field(ge=-1e12, le=1e12, allow_inf_nan=False)]
    actors: Annotated[list[Annotated[str, Field(max_length=80)]], Field(max_length=2)] = []
    region: Annotated[int, Field(ge=0, le=10**6)] | None = None
    disaster: Annotated[str, Field(max_length=40)] = "earthquake"
    severity: Annotated[float, Field(ge=0.0, le=1.0, allow_inf_nan=False)] = 0.5


class RerollBody(BaseModel):
    from_time: Annotated[float, Field(ge=-1e12, le=1e12, allow_inf_nan=False)]
    variant: Annotated[int, Field(ge=-(10**9), le=10**9)] = 0


# ---- helpers --------------------


def parse[T](kind: type[T], data: object) -> T:
    """Build a strict domain object from decoded JSON (lists become tuples, names become enums)."""
    try:
        return TypeAdapter(kind).validate_json(json.dumps(data))
    except (ValidationError, ValueError, TypeError) as exc:
        raise ProjectError(short_error(exc)) from exc


def parse_palette(text: str) -> dict[str, Any]:
    """A form field holding a JSON object of ``terrain: "#rrggbb"`` (empty: the default palette)."""
    if not text.strip():
        return {}
    try:
        value = json.loads(text)
    except ValueError as exc:
        msg = "palette must be a JSON object"
        raise ProjectError(msg) from exc
    if not isinstance(value, dict):
        msg = "palette must be a JSON object"
        raise ProjectError(msg)
    return {str(k): str(v).lower() for k, v in value.items()}  # pyright: ignore[reportUnknownVariableType, reportUnknownArgumentType]


def dump(value: object, kind: type[Any]) -> Any:
    adapter: TypeAdapter[Any] = TypeAdapter(kind)
    return adapter.dump_python(value, mode="json")  # pyright: ignore[reportArgumentType]


def _short(exc: ValidationError) -> str:
    errors = exc.errors(include_input=False, include_url=False, include_context=False)
    return "; ".join(f"{'.'.join(str(p) for p in e['loc'])}: {e['msg']}" for e in errors[:4])


def terrain_payload(grid: TerrainGrid) -> dict[str, Any]:
    rows = ["".join(TERRAIN_CHARS[Terrain(int(v))] for v in row) for row in grid.cells]
    return {
        "width": grid.width,
        "height": grid.height,
        "legend": {c: t.name.lower() for t, c in TERRAIN_CHARS.items()},
        "rows": rows,
    }


def people_json(people: People) -> dict[str, Any]:
    """A people as the UI sees it: its fields plus the derived temperament label."""
    data: dict[str, Any] = dump(people, People)
    data["temperament"] = temperament({f: data[f] for f in TRAIT_FIELDS})
    return data


def derived_json(project: Project) -> list[dict[str, Any]]:
    """Peoples born in the history (splits): their fields, plus who they split from and when."""
    return [
        {**people_json(person), "parent": parent, "born": year}
        for person, parent, year in project.born_peoples().values()
    ]


def summary(slug: str, project: Project) -> dict[str, Any]:
    regions = project.region_map()
    return {
        "slug": slug,
        "name": project.config.name,
        "config": dump(project.config, ProjectConfig),
        "peoples": [people_json(p) for p in project.peoples],
        "derived_peoples": derived_json(project),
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


DEFAULT_HOSTS = ["localhost", "127.0.0.1", "testserver"]
_VARIANT_CACHE_SIZE = 8  # re-rolled futures kept for scrubbing a previewed variant
_UNSAFE = {"POST", "PUT", "PATCH", "DELETE"}


class _TooLarge(BaseException):
    """Raised from the body reader. A BaseException on purpose: FastAPI turns any ordinary
    exception raised while reading a body into a generic 400, which would hide the 413."""


class SafetyMiddleware:
    """Pure-ASGI guard in front of every request.

    * Bodies are limited while they stream in, not just by the declared Content-Length, so a
      chunked upload cannot overshoot; a request declaring both framings is refused.
    * State-changing requests from another origin (a web page elsewhere) are refused.
    * With a token configured, API calls (but not the UI files or /api/health) need it.
    * Every response carries ``X-Content-Type-Options: nosniff``.
    """

    def __init__(self, app: ASGIApp, *, token: str | None = None) -> None:
        self.app = app
        self.token = token

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        started = False

        async def guarded_send(message: Message) -> None:
            nonlocal started
            if message["type"] == "http.response.start":
                started = True
                headers = [*message.get("headers", []), (b"x-content-type-options", b"nosniff")]
                message = {**message, "headers": headers}
            await send(message)

        async def refuse(
            status: int, detail: str, extra: list[tuple[bytes, bytes]] | None = None
        ) -> None:
            body = json.dumps({"detail": detail}).encode()
            await guarded_send(
                {
                    "type": "http.response.start",
                    "status": status,
                    "headers": [
                        (b"content-type", b"application/json"),
                        (b"content-length", str(len(body)).encode()),
                        *(extra or []),
                    ],
                }
            )
            await guarded_send({"type": "http.response.body", "body": body})

        headers = {k.lower(): v for k, v in scope["headers"]}
        path: str = scope["path"]
        if self.token and path.startswith("/api/") and path != "/api/health":
            offered = headers.get(b"authorization", b"").decode("latin-1")
            expected = f"Bearer {self.token}"
            if not hmac.compare_digest(offered.encode(), expected.encode()):
                await refuse(401, "an access token is required", [(b"www-authenticate", b"Bearer")])
                return

        if scope["method"] in _UNSAFE:
            origin = headers.get(b"origin")
            if origin is not None and not _same_origin(origin, headers.get(b"host")):
                await refuse(403, "cross-origin requests are not allowed")
                return
            length, chunked = headers.get(b"content-length"), b"transfer-encoding" in headers
            if length is not None and chunked:
                await refuse(400, "ambiguous request framing")
                return
            upload = scope["method"] == "POST" and path in {
                "/api/projects",
                "/api/map-preview",
                "/api/map-palette",
            }
            limit = MAX_UPLOAD_BODY if upload else MAX_JSON_BODY
            if length is not None and (not length.isdigit() or int(length) > limit):
                await refuse(413, "request body too large")
                return
            received = 0

            async def limited_receive() -> Message:
                nonlocal received
                message = await receive()
                if message["type"] == "http.request":
                    received += len(message.get("body", b""))
                    if received > limit:
                        raise _TooLarge
                return message

            try:
                await self.app(scope, limited_receive, guarded_send)
            except _TooLarge:
                if not started:
                    await refuse(413, "request body too large")
            return

        await self.app(scope, receive, guarded_send)


def _same_origin(origin: bytes, host: bytes | None) -> bool:
    if host is None:
        return False
    declared = origin.decode("latin-1").lower()
    return declared.split("://", 1)[-1] == host.decode("latin-1").lower()


def _require_unused_name(project: Project, name: str, own_id: str | None) -> None:
    """Refuse a name another people already has (case-insensitive); logs would be ambiguous."""
    wanted = name.strip().casefold()
    if any(x.id != own_id and x.name.strip().casefold() == wanted for x in project.all_peoples()):
        msg = "another people already has that name"
        raise ProjectError(msg)


def create_app(
    root: Path, *, token: str | None = None, allowed_hosts: tuple[str, ...] | None = None
) -> FastAPI:
    """Build the API with its projects stored under ``root``.

    There is no user system. By default only requests addressed to localhost are accepted (which
    also blocks DNS-rebinding), and browsers' cross-site requests are refused. ``token`` adds a
    shared secret that API calls must present as ``Authorization: Bearer <token>``;
    ``allowed_hosts`` widens the host check when serving beyond this machine.
    """
    store = ProjectStore(root)
    app = FastAPI(title="mapSimulation", docs_url="/api/docs", openapi_url="/api/openapi.json")
    router = APIRouter(prefix="/api")

    app.add_middleware(SafetyMiddleware, token=token)
    app.add_middleware(
        TrustedHostMiddleware,
        allowed_hosts=list(allowed_hosts) if allowed_hosts is not None else DEFAULT_HOSTS,
    )

    def reply(status: int, detail: str) -> JSONResponse:
        return JSONResponse({"detail": detail[:500]}, status_code=status)

    @app.exception_handler(RequestValidationError)
    def invalid_request(request: Request, exc: RequestValidationError) -> JSONResponse:
        # (the default handler echoes the offending input back, which can be huge or non-finite)
        parts = [f"{'.'.join(str(p) for p in e['loc'][1:])}: {e['msg']}" for e in exc.errors()[:5]]
        return reply(422, "; ".join(parts))

    @app.exception_handler(NotFoundError)
    def not_found(request: Request, exc: NotFoundError) -> JSONResponse:
        return reply(404, f"not found: {exc}")

    @app.exception_handler(EventNotFoundError)
    def event_not_found(request: Request, exc: EventNotFoundError) -> JSONResponse:
        return reply(404, str(exc))

    @app.exception_handler(ExistsError)
    def exists(request: Request, exc: ExistsError) -> JSONResponse:
        return reply(409, str(exc))

    @app.exception_handler(BusyError)
    def busy(request: Request, exc: BusyError) -> JSONResponse:
        return reply(409, str(exc))

    @app.exception_handler(OverloadedError)
    def overloaded(request: Request, exc: OverloadedError) -> JSONResponse:
        return reply(503, str(exc))

    @app.exception_handler(EditConflictError)
    def conflict(request: Request, exc: EditConflictError) -> JSONResponse:
        return reply(409, str(exc))

    @app.exception_handler(ProjectError)
    def bad_request(request: Request, exc: ProjectError) -> JSONResponse:
        return reply(400, str(exc))

    @app.exception_handler(ValueError)
    def bad_value(request: Request, exc: ValueError) -> JSONResponse:
        # Anything the domain layer rejects that was not already a ProjectError. Our own event
        # errors explain themselves; a validation error is summarised without its input; any
        # other ValueError might contain anything, so it gets a generic message.
        if isinstance(exc, ValidationError):
            return reply(400, _short(exc))
        if isinstance(exc, InvalidEventError | StampError):
            return reply(400, str(exc))
        return reply(400, "the request could not be processed")

    def mutate(
        slug: str, change: Callable[[Project], Project | EditResult], *, heavy: bool = False
    ) -> dict[str, Any]:
        """Load, change and save one project under its lock; return the new summary.

        Returns at once with 409 if another request holds the project, and (``heavy``) with 503
        if the server is already doing as much simulation as it will take on.
        """
        if not store.exists(slug):  # (before taking a lock, so unknown names allocate nothing)
            raise NotFoundError(f"project {slug!r}")
        with store.lock(slug):
            current = store.load(slug)  # (takes its own slot on a cache miss: never nest them)
            with ExitStack() as slots:
                if heavy:
                    slots.enter_context(store.heavy())
                result = change(current)
                project, warnings = (
                    (result.project, result.warnings)
                    if isinstance(result, EditResult)
                    else (result, ())
                )
                if not heavy and not project.is_built():
                    # a changed map/seed/terrain must be decoded again to save and summarise it
                    slots.enter_context(store.heavy())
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
        map: Annotated[UploadFile | None, File()] = None,
        template: Annotated[Template | None, Form()] = None,
        width: Annotated[Dimension, Form()] = DEFAULT_DIMENSION,
        height: Annotated[Dimension, Form()] = DEFAULT_DIMENSION,
        map_seed: Annotated[Seed | None, Form()] = None,
        seed: Annotated[Seed, Form()] = 0,
        target_cells_per_region: Annotated[int, Form()] = 64,
        detail: Annotated[int | None, Form()] = None,
        palette: Annotated[str, Form(max_length=1000)] = "",
        keep_rivers: Annotated[bool, Form()] = False,
    ) -> dict[str, Any]:
        if (map is None) == (template is None):
            msg = "give either a map image or a template, not both and not neither"
            raise ProjectError(msg)
        if store.exists(slug):  # cheap check first: a duplicate must not cost an image decode
            msg = f"a project named {slug!r} already exists"
            raise ExistsError(msg)
        fields: dict[str, Any] = {
            "name": name,
            "seed": seed,
            "target_cells_per_region": target_cells_per_region,
        }
        if map is not None:  # (how finely to read the picture, and the colours to read it by)
            if detail is not None:
                fields["max_dimension"] = detail
            fields["palette"] = parse_palette(palette)
            fields["keep_rivers"] = keep_rivers
        config = parse(ProjectConfig, fields)  # (validates the seed etc. before any real work)
        config = replace(
            config, layout_version=LAYOUT_RIVERS
        )  # (new projects get the newest regions: natural, rivers only)
        if map is not None:
            data = map.file.read(MAX_MAP_BYTES + 1)
            if len(data) > MAX_MAP_BYTES:
                # a JSONResponse is a valid reply; the annotation only describes the success body
                return reply(413, "map image is too large")  # type: ignore[return-value]
        elif template is not None:
            with store.heavy():
                data = grid_to_png(
                    generate_terrain(
                        template, width, height, seed if map_seed is None else map_seed
                    )
                )
            # the generated grid is one cell per pixel; keep it from being downscaled
            config = replace(config, max_dimension=max(DEFAULT_MAX_DIMENSION, width, height))
        else:
            raise AssertionError  # unreachable: exactly one source was checked above
        project = Project(config=config, map_bytes=data)
        with store.heavy():
            grid = project.terrain_grid()  # decodes and validates the image (ProjectError -> 400)
            project = replace(
                project,
                config=replace(config, sim=scaled_sea(config.sim, max(grid.width, grid.height))),
            )
            project.region_map()
        with store.lock(slug):
            store.create(slug, project)
        return summary(slug, project)

    @router.post("/map-preview")
    def preview_map(
        map: Annotated[UploadFile, File()],
        detail: Annotated[int, Form()] = DEFAULT_MAX_DIMENSION,
        palette: Annotated[str, Form(max_length=1000)] = "",
        keep_rivers: Annotated[bool, Form()] = False,
    ) -> dict[str, Any]:
        """The terrain a picture would be read as with this detail and palette; nothing is saved."""
        data = map.file.read(MAX_MAP_BYTES + 1)
        if len(data) > MAX_MAP_BYTES:
            return reply(413, "map image is too large")  # type: ignore[return-value]
        config = parse(
            ProjectConfig,
            {
                "name": "preview",
                "max_dimension": detail,
                "palette": parse_palette(palette),
                "keep_rivers": keep_rivers,
            },
        )
        with store.heavy():
            return terrain_payload(Project(config=config, map_bytes=data).terrain_grid())

    @router.post("/map-palette")
    def suggest_picture_palette(map: Annotated[UploadFile, File()]) -> dict[str, str]:
        """Colours the terrains of an uploaded picture seem to use; nothing is saved."""
        data = map.file.read(MAX_MAP_BYTES + 1)
        if len(data) > MAX_MAP_BYTES:
            return reply(413, "map image is too large")  # type: ignore[return-value]
        return _suggested(data)

    @router.get("/projects/{slug}/map-palette")
    def suggest_stored_palette(slug: Slug) -> dict[str, str]:
        """The same for the project's stored picture."""
        return _suggested(store.load(slug).map_bytes)

    def _suggested(data: bytes) -> dict[str, str]:
        try:
            with store.heavy():
                return suggest_palette(data)
        except MapImageError as exc:
            raise ProjectError(str(exc)) from exc

    @router.post("/projects/{slug}/map-reading")
    def read_map_again(slug: Slug, body: ReadingBody) -> dict[str, Any]:
        """The terrain the stored picture would be read as with this detail and palette.

        Nothing is saved (the DM's hand-painted corrections are left out, so the picture's own
        reading shows); saving goes through ``PUT .../config``, behind the history guard.
        """
        project = store.load(slug)
        config = parse(
            ProjectConfig,
            {
                "name": "preview",
                "max_dimension": body.detail,
                "palette": body.palette,
                "keep_rivers": body.keep_rivers,
            },
        )
        with store.heavy():
            return terrain_payload(
                Project(config=config, map_bytes=project.map_bytes).terrain_grid()
            )

    @router.get("/projects/{slug}")
    def get_project(slug: Slug) -> dict[str, Any]:
        return summary(slug, store.load(slug))

    @router.delete("/projects/{slug}", status_code=204)
    def delete_project(slug: Slug, confirm: Annotated[str, Query()] = "") -> Response:
        if confirm != slug:
            msg = "pass confirm=<project name (its slug)> to delete a project"
            raise ProjectError(msg)
        with store.lock(slug):
            store.delete(slug)
        return Response(status_code=204, headers={"X-Content-Type-Options": "nosniff"})

    @router.get("/projects/{slug}/map")
    def get_map(slug: Slug) -> Response:
        data = store.load(slug).map_bytes
        return Response(content=data, media_type=media_type(data))

    # ---- terrain, regions, names --------------------

    @router.get("/projects/{slug}/terrain")
    def get_terrain(slug: Slug) -> dict[str, Any]:
        return terrain_payload(store.load(slug).terrain_grid())

    @router.post("/map-templates/preview")
    def preview_template(body: TemplateBody) -> dict[str, Any]:
        with store.heavy():
            return terrain_payload(
                generate_terrain(body.template, body.width, body.height, body.seed)
            )

    @router.post("/projects/{slug}/terrain-stamp")
    def preview_stamp(slug: Slug, body: StampBody) -> dict[str, Any]:
        """Cells a stamp would change; read-only, nothing is saved until corrections are applied."""
        grid = store.load(slug).terrain_grid()  # (takes its own slot on a cache miss: never nest)
        with store.heavy():
            cells = stamp_cells(grid, body.kind, body.points, body.size, body.seed)
        return {
            "cells": [
                {"x": x, "y": y, "terrain": t.name.lower()} for (x, y), t in sorted(cells.items())
            ]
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
            heavy=True,  # modified() may build the new region layout to check the history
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
                    "value": region_value(r, project.config.sim.land_value),
                    "neighbors": sorted(regions.neighbors[r.id]),
                    "barriers": {
                        str(n): regions.barrier(r.id, n) for n in sorted(regions.neighbors[r.id])
                    },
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

        def change(p: Project) -> Project:
            chosen = config
            if chosen.max_dimension != p.config.max_dimension:
                before = p.terrain_grid()
                after = Project(config=chosen, map_bytes=p.map_bytes).terrain_grid()
                if (before.width, before.height) != (after.width, after.height):
                    # corrections and region names are cell coordinates, which a new grid moves
                    chosen = replace(chosen, terrain_overrides=(), region_names=())
            return p.modified(config=chosen, discard_history=body.discard_history)

        return mutate(
            slug, change, heavy=True
        )  # modified() may build the new layout to check history

    # ---- peoples --------------------

    @router.post("/projects/{slug}/peoples", status_code=201)
    def add_people(slug: Slug, body: dict[str, Any]) -> dict[str, Any]:
        people = parse(People, body)  # strict: a non-integer home_region is rejected, not coerced
        home = people.home_region

        def change(p: Project) -> Project:
            _require_unused_name(p, people.name, None)
            added = p.evolve(peoples=(*p.peoples, replace(people, home_region=None, origin="dm")))
            return added if home is None else added.choose_homeland(people.id, home)

        return mutate(slug, change)

    @router.post("/projects/{slug}/peoples/fill")
    def fill(slug: Slug, body: FillBody) -> dict[str, Any]:
        return mutate(slug, lambda p: fill_peoples(p, body.count))

    @router.patch("/projects/{slug}/peoples/{people_id}")
    def patch_people(slug: Slug, people_id: str, body: dict[str, Any]) -> dict[str, Any]:
        allowed = {"name", "color", "favor", *TRAIT_FIELDS}
        if set(body) - allowed:
            msg = f"editable fields: {sorted(allowed)}"
            raise ProjectError(msg)

        def change(p: Project) -> Project | EditResult:
            current = next((x for x in p.peoples if x.id == people_id), None)
            born = p.born_peoples().get(people_id) if current is None else None
            if born is not None:
                current = born[0]
            if current is None:
                msg = f"unknown people {people_id!r}"
                raise ProjectError(msg)
            try:
                updated = replace(current, **body)
            except (ValidationError, ValueError, TypeError) as exc:
                raise ProjectError(short_error(exc)) from exc
            _require_unused_name(p, updated.name, people_id)
            if born is not None:
                return edit_born_people(p, updated)  # (replays the history: see heavy below)
            return p.evolve(peoples=tuple(updated if x.id == people_id else x for x in p.peoples))

        # (heavy: editing a born people rebuilds the region map and replays the whole history)
        return mutate(slug, change, heavy=True)

    @router.delete("/projects/{slug}/peoples/{people_id}")
    def remove_people(slug: Slug, people_id: str) -> dict[str, Any]:
        def change(p: Project) -> Project:
            if people_id not in {x.id for x in p.peoples}:
                msg = f"unknown people {people_id!r}"
                raise ProjectError(msg)
            return p.evolve(peoples=tuple(x for x in p.peoples if x.id != people_id))

        return mutate(slug, change)

    @router.put("/projects/{slug}/peoples/{people_id}/homeland")
    def set_homeland(slug: Slug, people_id: str, body: HomelandBody) -> dict[str, Any]:
        return mutate(slug, lambda p: p.choose_homeland(people_id, body.region))

    # ---- simulation and history --------------------

    @router.post("/projects/{slug}/simulate")
    def simulate(slug: Slug) -> dict[str, Any]:
        return mutate(slug, simulate_project, heavy=True)

    @router.delete("/projects/{slug}/history")
    def clear_history(slug: Slug) -> dict[str, Any]:
        return mutate(slug, lambda p: p.clear_history())

    def relation_view(r: Relation) -> dict[str, Any]:
        return {
            "a": r.a,
            "b": r.b,
            "at_war": r.at_war,
            "kinship": r.kinship,
            "bond": r.bond,
            "war_name": r.war_name,
            "war_cause": CAUSE_PHRASES.get(r.war_cause or ""),
            "allied": r.allied,
            "trading": r.trading,
            "suzerain": r.suzerain,
            "vassalages": r.vassalages,
            "wars": r.wars,
            "wins": r.wins,
            "stalemates": r.stalemates,
            "alliances": r.alliances,
            "betrayals": r.betrayals,
            "routes": r.routes,
            "first_contact": r.first_contact,
            "last_contact": r.last_contact,
            "events": r.event_ids,
        }

    def culture_view(state: WorldState, pid: str) -> dict[str, Any] | None:
        """The people's culture as the replayed state has it, with who shares or is akin to it."""
        ident = state.culture_of.get(pid)
        if ident is None:
            return None
        culture = state.cultures[ident]
        others = [p for p in sorted(state.culture_of) if p != pid and state.peoples[p].alive]
        return {
            "id": ident,
            "name": culture.name,
            "customs": list(culture.customs),
            "lineage": [{"id": c, "name": state.cultures[c].name} for c in state.lineage(ident)],
            "kindred": [p for p in others if state.kinship(pid, p) == 1.0],
            "related": [p for p in others if state.kinship(pid, p) == 0.5],
        }

    def group_ref(
        pid: str, held: Mapping[str, str], names: Mapping[str, str]
    ) -> dict[str, str] | None:
        """``{id, name}`` of the culture or faith ``pid`` holds in ``held``, or None."""
        ident = held.get(pid)
        return None if ident is None or ident not in names else {"id": ident, "name": names[ident]}

    def place_view(p: Place) -> dict[str, Any]:
        return {
            "id": p.id,
            "name": p.name,
            "kind": p.kind,
            "region": p.region,
            "founder": p.founder,
            "founded": p.founded,
            "fell": p.fell,
            "cause": p.fell_cause,
        }

    def places_view(state: WorldState, pid: str, events: tuple[Event, ...]) -> dict[str, Any]:
        """A people's places: those standing in its lands now, ruins in them or of its making,
        and everything it founded (with whether and when each fell)."""
        mine = set(state.regions_of.get(pid, ()))
        held = [p for r in sorted(mine) for p in state.standing_in(r)]
        ruins = [
            p
            for p in sorted(state.places.values(), key=lambda p: (p.fell or 0.0, p.id))
            if p.fell is not None and (p.region in mine or p.founder == pid)
        ]
        return {
            "held": [place_view(p) for p in held],
            "ruins": [place_view(p) for p in ruins],
            "founded": places_founded(events, pid),
        }

    def faith_view(state: WorldState, pid: str) -> dict[str, Any] | None:
        """The people's faith as the replayed state has it, and who shares it or follows a rival."""
        ident = state.faith_of.get(pid)
        if ident is None:
            return None
        faith = state.faiths[ident]
        others = [p for p in sorted(state.faith_of) if p != pid and state.peoples[p].alive]
        return {
            "id": ident,
            "name": faith.name,
            "tenets": list(faith.tenets),
            "lineage": [
                {"id": f, "name": state.faiths[f].name} for f in state.faith_lineage(ident)
            ],
            "followers": [p for p in others if state.bond(pid, p) == 1.0],
            "heretics": [p for p in others if state.bond(pid, p) == -1.0],
            "unbelievers": [p for p in others if state.bond(pid, p) == -0.5],
        }

    def replayed_until(
        project: Project, time: float | None
    ) -> tuple[float, tuple[Event, ...], WorldState]:
        """(time, events up to it, the world state then); the default time is the end."""
        at = project.config.end_year if time is None else time
        if not math.isfinite(at):
            msg = "time must be a finite number"
            raise ProjectError(msg)
        chosen = tuple(e for e in project.ordered_events() if e.time <= at)
        try:
            with store.heavy():  # building the context and replaying costs real CPU
                ctx = SimContext(
                    project.region_map(), {p.id: p for p in project.peoples}, project.config.sim
                )
                state = replay(ctx, chosen, project.config.start_year)
        except InvalidEventError as exc:
            msg = f"the history does not replay cleanly: {exc}"
            raise ProjectError(msg) from exc
        return at, chosen, state

    def world_view(state: WorldState, at: float) -> dict[str, Any]:
        """The world at ``at`` as the browser draws it (``/state`` and ``/variant-state``)."""
        culture_names = {i: c.name for i, c in state.cultures.items()}
        faith_names = {i: f.name for i, f in state.faiths.items()}
        peoples = {
            pid: {
                "alive": s.alive,
                "population": round(state.population_at(pid, at), 1),
                "regions": len(state.regions_of.get(pid, ())),
                "culture": group_ref(pid, state.culture_of, culture_names),
                "faith": group_ref(pid, state.faith_of, faith_names),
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
            "vassals": [
                {"vassal": v, "suzerain": s, "since": since}
                for v, (s, since) in sorted(state.vassals.items())
            ],
            "ruined": {str(r): y for r, y in sorted(state.ruined_until.items()) if y > at},
            "places": {
                str(r): [place_view(p) for p in state.places_in(r)]
                for r in sorted({p.region for p in state.places.values()})
            },
        }

    @router.get("/projects/{slug}/state")
    def world_state(
        slug: Slug, time: Annotated[float | None, Query(allow_inf_nan=False)] = None
    ) -> dict[str, Any]:
        """The world as it stood at ``time`` (default: the end): owners, populations, relations."""
        at, _, state = replayed_until(store.load(slug), time)
        return world_view(state, at)

    # Recent re-rolled futures, so scrubbing a previewed variant does not re-simulate on every
    # frame. Keyed by a digest of everything the re-roll reads, so an edit can never hit a stale
    # entry; in memory only, bounded, never saved.
    variant_lock = threading.Lock()
    variant_cache: OrderedDict[tuple[str, str, float, int], EditResult] = OrderedDict()

    def rolled_variant(slug: str, project: Project, from_time: float, variant: int) -> EditResult:
        fingerprint = hashlib.sha256(
            repr((project.config, project.peoples, project.events)).encode()
        ).hexdigest()
        key = (slug, fingerprint, from_time, variant)
        with variant_lock:  # (requests run on worker threads; never held across the re-roll)
            hit = variant_cache.get(key)
            if hit is not None:
                variant_cache.move_to_end(key)
                return hit
        with store.heavy():
            result = reroll(project, from_time, variant=variant)
        with variant_lock:
            variant_cache[key] = result
            while len(variant_cache) > _VARIANT_CACHE_SIZE:
                variant_cache.popitem(last=False)
        return result

    @router.post("/projects/{slug}/variant-state")
    def variant_state(slug: Slug, body: VariantBody) -> dict[str, Any]:
        """The world at ``time`` in a re-rolled future (nothing is saved).

        The past before ``from_time`` is the real history; after it the dice change with
        ``variant``. To keep the variant, post the same ``from_time`` and ``variant`` to
        ``/reroll``.
        """
        project = store.load(slug)
        other = rolled_variant(slug, project, body.from_time, body.variant)
        at, _, state = replayed_until(other.project, body.time)
        view = world_view(state, at)
        view.update(
            variant=body.variant,
            from_time=body.from_time,
            end_year=project.config.end_year,
            stats=timeline_stats(other.project, state, at),
            warnings=len(other.warnings),
        )
        return view

    @router.get("/projects/{slug}/relations")
    def peoples_relations(
        slug: Slug,
        people: str | None = None,
        time: Annotated[float | None, Query(allow_inf_nan=False)] = None,
    ) -> dict[str, Any]:
        """Who has dealt with whom up to ``time``: wars, treaties, betrayals and trade routes."""
        project = store.load(slug)
        if people is not None and people not in {p.id for p in project.all_peoples()}:
            raise NotFoundError("people")
        at, chosen, state = replayed_until(project, time)
        return {
            "time": at,
            "relations": [relation_view(r) for r in relations(chosen, state, people)],
        }

    @router.get("/projects/{slug}/peoples/{people_id}/details")
    def people_details(
        slug: Slug,
        people_id: str,
        time: Annotated[float | None, Query(allow_inf_nan=False)] = None,
    ) -> dict[str, Any]:
        """A people's highlights and its relations as they stood at ``time`` (default: the end)."""
        project = store.load(slug)
        if people_id not in {p.id for p in project.all_peoples()}:
            raise NotFoundError("people")
        at, chosen, state = replayed_until(project, time)
        deaths = {pid: s.as_of for pid, s in state.peoples.items() if not s.alive}
        highlights = key_events(chosen, people_id)
        texts = render_events(project, highlights)
        people_names = {p.id: p.name for p in project.all_peoples()}
        return {
            "people": people_id,
            "time": at,
            "key_events": [event_view(e, t) for e, t in zip(highlights, texts, strict=True)],
            "wars": wars_of(chosen, people_id, deaths),
            "rulers": rulers_of(chosen, people_id, deaths.get(people_id)),
            "culture": culture_view(state, people_id),
            "culture_history": culture_history(chosen, people_id, deaths.get(people_id)),
            "epithet": epithet_of(chosen, people_id, deaths.get(people_id)),
            "myths": [
                {**m, "text": render_text(str(m["text"]), peoples=people_names, regions=())}
                for m in myths_of(chosen, people_id, deaths.get(people_id))
            ],
            "places": places_view(state, people_id, chosen),
            "faith": faith_view(state, people_id),
            "faith_history": faith_history(chosen, people_id, deaths.get(people_id)),
            "relations": [relation_view(r) for r in relations(chosen, state, people_id)],
        }

    @router.get("/projects/{slug}/eras")
    def list_eras(slug: Slug) -> dict[str, Any]:
        """The named ages of the history, with legends, as they read now (names resolved)."""
        project = store.load(slug)
        return {"eras": era_views(project)}

    @router.get("/projects/{slug}/events")
    def list_events(
        slug: Slug,
        people: str | None = None,
        kind: Annotated[list[EventKind] | None, Query(max_length=len(EventKind))] = None,
        region: Annotated[int | None, Query(ge=0, le=10**9)] = None,
        pinned: bool | None = None,
        touched: bool = False,
        start: Annotated[float | None, Query(allow_inf_nan=False)] = None,
        end: Annotated[float | None, Query(allow_inf_nan=False)] = None,
        offset: Annotated[int, Query(ge=0, le=10**9)] = 0,
        limit: Annotated[int, Query(ge=1, le=1000)] = 200,
    ) -> dict[str, Any]:
        project = store.load(slug)
        if region is not None and project.layout_status() == "changed":
            # region numbers in the history no longer point at the same places
            msg = "the map changed since this history was written, so regions cannot be matched"
            raise ProjectError(msg)
        chosen = [
            e
            for e in project.ordered_events()
            if (people is None or people in e.actors)
            and (not kind or e.kind in kind)
            and (region is None or touches_region(e, region))
            and (pinned is None or e.pinned == pinned)
            and (start is None or e.time >= start)
            and (end is None or e.time <= end)
        ]
        page = chosen[offset : offset + limit]
        texts = render_events(project, page)
        body: dict[str, Any] = {
            "total": len(chosen),
            "offset": offset,
            "events": [event_view(e, t) for e, t in zip(page, texts, strict=True)],
        }
        if (
            touched
        ):  # how many of ALL the chosen events concern each region (the map highlights them)
            counts: dict[str, int] = {}
            for e in chosen:
                for r in event_regions(e):
                    counts[str(r)] = counts.get(str(r), 0) + 1
            body["touched"] = counts
        return body

    @router.get("/projects/{slug}/peoples/{people_id}/log")
    def people_history(slug: Slug, people_id: str) -> dict[str, Any]:
        project = store.load(slug)
        if people_id not in {p.id for p in project.all_peoples()}:
            raise NotFoundError("people")
        log = people_log(project.events, people_id)
        texts = render_events(project, log)
        return {
            "people": people_id,
            "events": [event_view(e, t) for e, t in zip(log, texts, strict=True)],
        }

    def export_inputs(project: Project) -> tuple[dict[str, float] | None, WorldState | None]:
        """The replayed state an export reads (who ended when, who holds what), if it replays."""
        if project.layout_status() == "changed":  # (else region ids no longer mean the same places)
            return None, None
        try:
            _, _, state = replayed_until(project, None)
        except ProjectError:  # a history that does not replay, or a busy server: no end dates
            return None, None
        return {pid: s.as_of for pid, s in state.peoples.items() if not s.alive}, state

    @router.get("/projects/{slug}/print.html")
    def print_history(slug: Slug) -> Response:
        """The chronicle as a print-ready page (open it and print, or save as PDF)."""
        project = store.load(slug)
        deaths, state = export_inputs(project)
        page = markdown_to_html(export_markdown(project, deaths, state), project.config.name)
        return Response(page, media_type="text/html; charset=utf-8")

    @router.get("/projects/{slug}/export.md")
    def export_history(slug: Slug) -> Response:
        project = store.load(slug)
        deaths, state = export_inputs(project)
        return Response(
            export_markdown(project, deaths, state),
            media_type="text/markdown; charset=utf-8",
            headers={"Content-Disposition": f'attachment; filename="{slug}-history.md"'},
        )

    # ---- editing history --------------------

    @router.patch("/projects/{slug}/events/{event_id}")
    def patch_event(slug: Slug, event_id: str, body: EditBody) -> dict[str, Any]:
        return mutate(
            slug, lambda p: edit_event(p, event_id, body.patch, mode=body.mode), heavy=True
        )

    @router.post("/projects/{slug}/rename")
    def rename(slug: Slug, body: RenameBody) -> dict[str, Any]:
        """Rename a war, faith, culture or place everywhere the record uses its name."""
        return mutate(slug, lambda p: rename_lore(p, body.kind, body.id, body.name))

    @router.delete("/projects/{slug}/events/{event_id}")
    def remove_event(slug: Slug, event_id: str, mode: Mode = "resimulate") -> dict[str, Any]:
        return mutate(slug, lambda p: delete_event(p, event_id, mode=mode), heavy=True)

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

        return mutate(slug, change, heavy=True)

    @router.post("/projects/{slug}/hand", status_code=201)
    def hand_order(slug: Slug, body: HandBody) -> dict[str, Any]:
        """Order a disaster, war, alliance or trade change at a moment; the future re-simulates."""

        def change(p: Project) -> EditResult:
            event = order_event(
                p,
                new_event_id(p),
                body.order,
                body.time,
                actors=tuple(body.actors),
                region=body.region,
                disaster=body.disaster,
                severity=body.severity,
            )
            return insert_event(p, event, mode="resimulate")

        return mutate(slug, change, heavy=True)

    @router.post("/projects/{slug}/compare")
    def compare_timelines(slug: Slug, body: CompareBody) -> dict[str, Any]:
        """The current history beside the same world re-rolled from the start (``variant``).

        Nothing is saved: pinned facts and homelands are kept, the dice change. To keep the other
        timeline, post the same ``variant`` to ``/reroll`` with ``from_time`` at the first year.
        """
        project = store.load(slug)
        with store.heavy():
            other = reroll(project, project.config.start_year, variant=body.variant)
        end = project.config.end_year
        _, _, now_state = replayed_until(project, None)
        _, _, alt_state = replayed_until(other.project, None)
        return {
            "variant": body.variant,
            "from_time": project.config.start_year,
            "current": timeline_stats(project, now_state, end),
            "alternate": timeline_stats(other.project, alt_state, end),
            "warnings": len(other.warnings),
        }

    @router.post("/projects/{slug}/reroll")
    def reroll_future(slug: Slug, body: RerollBody) -> dict[str, Any]:
        return mutate(slug, lambda p: reroll(p, body.from_time, variant=body.variant), heavy=True)

    app.include_router(router)
    app.state.store = store  # (exposed so tests can reach the store)
    # The browser UI (plain files, no build step) is served from the same origin as the API.
    app.mount("/", StaticFiles(directory=WEB_DIR, html=True), name="web")
    return app
