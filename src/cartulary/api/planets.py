"""HTTP routes for planets (``/api/planets``), kept apart from the flat projects.

A planet is stored as one folder under ``<root>/.planets/<slug>`` (a name no project slug can
have, so the two never collide). The routes follow the same safety rules as the rest of the API:
slugs are validated, nothing a client sends becomes a path except through ``PlanetStore.path``,
errors are plain ``ProjectError`` messages, and simulating is bounded and limited to a couple at a
time.
"""

import hashlib
import json
import math
import re
import shutil
import threading
import time
from collections import OrderedDict
from collections.abc import Callable, Generator
from contextlib import contextmanager
from dataclasses import replace
from pathlib import Path
from typing import Annotated, Any

import numpy as np
from fastapi import APIRouter, Query, Response
from fastapi import Path as PathParam
from pydantic import BaseModel, Field, TypeAdapter, ValidationError

from cartulary.api.models import (
    CompareBody,
    EditBody,
    HandBody,
    PlanetZonePreviewBody,
    RerollBody,
    VariantBody,
    ZoneBody,
    warning_view,
)
from cartulary.api.store import (
    SLUG_PATTERN,
    BusyError,
    ExistsError,
    NotFoundError,
    OverloadedError,
)
from cartulary.api.views import (
    culture_faith_refs,
    details_payload,
    event_view,
    notable_payload,
    place_view,
    relation_view,
    scars_view,
    zone_preview_view,
)
from cartulary.compare import timeline_stats
from cartulary.edit import (
    EditResult,
    EditWarning,
    Mode,
    carried_facts,
    delete_event,
    edit_event,
    insert_event,
    new_event_id,
    reroll,
    warnings_in,
)
from cartulary.hand import order_event
from cartulary.history import (
    era_views,
    export_markdown,
    markdown_to_html,
    render_events,
    touches_region,
)
from cartulary.mapgen import Template
from cartulary.mapgrid import Terrain
from cartulary.model import Event, People, SimParams
from cartulary.planet.service import (
    PLANET_FILE,
    RASTER_HEIGHT,
    RASTER_WIDTH,
    READABLE_VERSIONS,
    Planet,
    PlanetConfig,
    generated_peoples,
    load_planet,
    preview_world,
    raster_of,
    save_planet,
    simulate_planet,
)
from cartulary.project import ProjectError
from cartulary.relations import relations
from cartulary.sim.state import WorldState
from cartulary.zones import regions_under, zone_event

MAX_PLANETS = 30
MAX_HEAVY = 2
MAX_LISTED_EVENTS = 20_000
MAX_STORY = 300  # the most recent events of one region that its story shows
MAX_CARRIED = 30  # pinned events one settings change will carry over (each re-runs the future)
CARRY_SECONDS = 25.0  # ...and the time it may spend on them before the rest are dropped
VARIANT_CACHE_SIZE = 2  # re-rolled futures kept for scrubbing a previewed variant
CACHE_SIZE = 3  # planets kept loaded (each can hold up to MAX_EVENTS events)
_SLUG = re.compile(SLUG_PATTERN)
Slug = Annotated[str, PathParam(pattern=SLUG_PATTERN)]


class PlanetBody(BaseModel):
    slug: Annotated[str, Field(pattern=SLUG_PATTERN)]
    name: Annotated[str, Field(min_length=1, max_length=60)]
    template: Template = Template.CONTINENT
    seed: Annotated[int, Field(ge=0, lt=2**31)] = 0
    frequency: Annotated[int, Field(ge=4, le=48)] = 24
    target_cells_per_region: Annotated[int, Field(ge=4, le=400)] = 40
    peoples: Annotated[int, Field(ge=1, le=24)] = 8
    start_year: Annotated[float, Field(allow_inf_nan=False, ge=-1e6, le=1e6)] = 0.0
    end_year: Annotated[float, Field(allow_inf_nan=False, ge=-1e6, le=1e6)] = 1000.0


class PreviewBody(BaseModel):
    template: Template = Template.CONTINENT
    seed: Annotated[int, Field(ge=0, lt=2**31)] = 0
    frequency: Annotated[int, Field(ge=4, le=48)] = 24
    target_cells_per_region: Annotated[int, Field(ge=4, le=400)] = 40


PREVIEW_WIDTH, PREVIEW_HEIGHT = 360, 180


class PlanetUpdate(BaseModel):
    """A planet's whole settings, as the setup dialog sends them (checked again on arrival)."""

    name: Annotated[str, Field(min_length=1, max_length=60)]
    template: Template
    seed: Annotated[int, Field(ge=0, lt=2**31)]
    frequency: Annotated[int, Field(ge=4, le=48)]
    target_cells_per_region: Annotated[int, Field(ge=4, le=400)]
    start_year: Annotated[float, Field(allow_inf_nan=False, ge=-1e6, le=1e6)]
    end_year: Annotated[float, Field(allow_inf_nan=False, ge=-1e6, le=1e6)]
    peoples: Annotated[list[dict[str, Any]], Field(min_length=1, max_length=24)]
    sim: dict[str, Any] | None = None


class RegionNameBody(BaseModel):
    """A region's new name; ``null`` (or blank) restores the generated one."""

    name: Annotated[str | None, Field(max_length=60)] = None


class NewPeoplesBody(BaseModel):
    count: Annotated[int, Field(ge=1, le=8)] = 1
    seed: Annotated[int, Field(ge=0, lt=2**31)] = 0
    existing_ids: Annotated[list[str], Field(max_length=24)] = []
    existing_names: Annotated[list[str], Field(max_length=24)] = []


def _parse_config(data: dict[str, Any]) -> PlanetConfig:
    """Strict domain validation of settings that arrived as JSON.

    The error names the settings that are wrong (by path, never by the values sent).
    """
    try:
        return TypeAdapter(PlanetConfig).validate_json(json.dumps(data))
    except ValidationError as exc:
        where = sorted({".".join(str(p) for p in e["loc"]) or "settings" for e in exc.errors()})
        msg = f"those planet settings are not valid: {', '.join(where[:4])}"
        raise ProjectError(msg) from exc
    except (ValueError, TypeError) as exc:
        msg = "those planet settings are not valid"
        raise ProjectError(msg) from exc


class PlanetStore:
    def __init__(self, root: Path) -> None:
        self.root = (root / ".planets").resolve()  # (made when the first planet is saved)
        self._guard = threading.Lock()
        self._busy: set[str] = set()
        self._work = threading.BoundedSemaphore(MAX_HEAVY)
        self._cache: dict[str, tuple[int, Planet]] = {}

    def path(self, slug: str) -> Path:
        if not _SLUG.fullmatch(slug):
            msg = "the planet's name is not valid"
            raise ProjectError(msg)
        return self.root / slug

    def exists(self, slug: str) -> bool:
        folder = self.path(slug)
        return not folder.is_symlink() and (folder / PLANET_FILE).is_file()

    def slugs(self) -> list[str]:
        if not self.root.is_dir():
            return []
        return sorted(
            p.name
            for p in self.root.iterdir()
            if _SLUG.fullmatch(p.name) and not p.is_symlink() and (p / PLANET_FILE).is_file()
        )

    def describe(self, slug: str) -> dict[str, Any]:
        """What the list shows of a planet, read from its settings only (no geometry, no replay).

        A file that cannot be read is listed as broken, so it can still be seen and deleted.
        """
        try:
            document = json.loads((self.path(slug) / PLANET_FILE).read_text(encoding="utf-8"))
            c = document["config"]
            if document["schema_version"] not in READABLE_VERSIONS:
                raise ValueError  # (an older file: listed as unreadable, so it can be deleted)
            return {
                "slug": slug,
                "name": str(c["name"]),
                "template": str(c["template"]),
                "frequency": int(c["frequency"]),
                "peoples": len(c["peoples"]) if isinstance(c["peoples"], list) else 0,
                "end_year": float(c["end_year"]),
                "broken": False,
            }
        except (OSError, ValueError, KeyError, TypeError):
            return {
                "slug": slug,
                "name": slug,
                "template": "?",
                "frequency": 0,
                "peoples": 0,
                "end_year": 0.0,
                "broken": True,
            }

    @contextmanager
    def heavy(self) -> Generator[None]:
        if not self._work.acquire(timeout=5.0):
            msg = "the server is busy simulating; try again in a moment"
            raise OverloadedError(msg)
        try:
            yield
        finally:
            self._work.release()

    @contextmanager
    def lock(self, slug: str) -> Generator[None]:
        with self._guard:
            if slug in self._busy:
                msg = f"planet {slug!r} is being changed by another request"
                raise BusyError(msg)
            self._busy.add(slug)
        try:
            yield
        finally:
            with self._guard:
                self._busy.discard(slug)

    def load(self, slug: str) -> Planet:
        if not self.exists(slug):
            raise NotFoundError(f"planet {slug!r}")
        stamp = (self.path(slug) / PLANET_FILE).stat().st_mtime_ns
        with self._guard:
            cached = self._cache.get(slug)
        if cached is not None and cached[0] == stamp:
            return cached[1]
        with self.heavy():
            planet = load_planet(self.path(slug))
        with self._guard:
            while len(self._cache) >= CACHE_SIZE:
                self._cache.pop(next(iter(self._cache)), None)
            self._cache[slug] = (stamp, planet)
        return planet

    def create(self, slug: str, planet: Planet) -> None:
        with self._guard:  # (the count and the save are one step, so creates cannot overshoot)
            if self.exists(slug):
                msg = f"a planet named {slug!r} already exists"
                raise ExistsError(msg)
            if len(self.slugs()) >= MAX_PLANETS:
                msg = f"at most {MAX_PLANETS} planets can be kept"
                raise ProjectError(msg)
            self.root.mkdir(parents=True, exist_ok=True)
            save_planet(planet, self.path(slug))

    def replace(self, slug: str, planet: Planet) -> None:
        """Overwrite a saved planet (its settings changed and the history was run again).

        The caller holds this planet's lock (``lock``); the file is replaced atomically.
        """
        save_planet(planet, self.path(slug))
        with self._guard:
            self._cache.pop(slug, None)

    def delete(self, slug: str) -> None:
        if not self.exists(slug):
            raise NotFoundError(f"planet {slug!r}")
        shutil.rmtree(self.path(slug))
        with self._guard:
            self._cache.pop(slug, None)


def _rle(values: np.ndarray) -> list[list[int]]:
    from cartulary.api.app import rle  # (imported late: app builds this router)

    return rle(values)


def _terrain_name(value: int) -> str:
    return Terrain(value).name.lower()


def _people_json(people: People) -> dict[str, Any]:
    return {"id": people.id, "name": people.name, "color": people.color}


def summary(slug: str, planet: Planet) -> dict[str, Any]:
    config = TypeAdapter(PlanetConfig).dump_python(planet.config, mode="json")
    return {
        "slug": slug,
        "config": config,
        "sim": TypeAdapter(SimParams).dump_python(planet.config.params(), mode="json"),
        "peoples": [_people_json(p) for p in planet.all_peoples()],
        "cells": planet.sphere.count,
        "land_cells": int((planet.cells != Terrain.WATER).sum()),
        "region_count": len(planet.map.regions),
        "event_count": len(planet.events),
        "start_year": planet.config.start_year,
        "end_year": planet.config.end_year,
    }


def globe_payload(planet: Planet) -> dict[str, Any]:
    """The geometry a client needs to draw the planet, once: terrain and region per raster pixel."""
    raster = raster_of(planet)
    pm = planet.map
    names = planet.region_names()
    regions: list[dict[str, Any]] = []
    for region in pm.regions:
        x, y, z = region.centroid
        regions.append(
            {
                "id": region.id,
                "name": names[region.id],
                "landmass": region.landmass,
                "cells": region.cell_count,
                "lat": round(math.degrees(math.asin(max(-1.0, min(1.0, z)))), 3),
                "lon": round(math.degrees(math.atan2(y, x)), 3),
                "terrain": region.dominant_terrain.name.lower(),
                "coastal": region.coastal,
                "neighbors": sorted(pm.neighbors[region.id]),
            }
        )
    return {
        "width": RASTER_WIDTH,
        "height": RASTER_HEIGHT,
        "legend": [_terrain_name(int(t)) for t in Terrain],
        "terrain_rle": _rle(planet.cells[raster]),
        "region_rle": _rle(pm.labels[raster]),
        "regions": regions,
        "orphaned_names": [
            {"name": o.name, "lat": o.lat, "lon": o.lon} for o in planet.orphaned_region_names()
        ],
    }


def state_payload(planet: Planet, state: WorldState, at: float) -> dict[str, Any]:
    def pairs(keys: Any) -> list[list[str]]:
        return sorted(sorted(k) for k in keys)

    peoples: dict[str, Any] = {}
    for pid, held in sorted(state.peoples.items()):
        who = state.person(pid)
        peoples[pid] = {
            "name": who.name,
            "color": who.color,
            "alive": held.alive,
            "population": round(state.population_at(pid, at)),
            "regions": len(state.regions_of.get(pid, ())),
            **culture_faith_refs(state, pid),
        }
    return {
        "time": at,
        "owners": state.owner,
        "peoples": peoples,
        "wars": [
            {"aggressor": w.aggressor, "defender": w.defender, "name": w.name, "since": w.started}
            for w in state.wars.values()
        ],
        "alliances": pairs(state.alliances),
        "trade": pairs(state.trade),
        "vassals": [
            {"vassal": v, "suzerain": s, "since": since}
            for v, (s, since) in sorted(state.vassals.items())
        ],
        "ruined": {str(r): y for r, y in sorted(state.ruined_until.items()) if y > at},
        "scars": scars_view(state, at),
        "places": {
            str(r): [place_view(p) for p in state.places_in(r)]
            for r in sorted({p.region for p in state.places.values()})
        },
    }


def events_payload(planet: Planet) -> dict[str, Any]:
    """The chronicle for the log, oldest first. Rulers' successions are left out, and so are notes
    except the DM's own and the warnings left by pinned events that could not happen."""
    story = [
        e
        for e in planet.ordered_events()
        if e.kind.value != "succession"
        and (e.kind.value != "note" or e.pinned or e.payload.get("warning"))
    ]
    listed = [
        {
            "id": e.id,
            "time": e.time,
            "kind": e.kind.value,
            "actors": list(e.actors),
            "region": e.region,
            "text": e.text,
            "pinned": e.pinned,
            "source": e.source,
            "warning": bool(e.payload.get("warning")),
        }
        for e in story[:MAX_LISTED_EVENTS]
    ]
    return {
        "total": len(planet.events),
        "events": listed,
        "truncated": len(story) > MAX_LISTED_EVENTS,
    }


def _replayed_until(
    planet: Planet, time: float | None
) -> tuple[float, tuple[Event, ...], WorldState]:
    """(time, events up to it, the world then); the time is clamped to the planet's span."""
    at = planet.config.end_year if time is None else time
    at = max(planet.config.start_year, min(planet.config.end_year, at))
    chosen = tuple(e for e in planet.ordered_events() if e.time <= at)
    return at, chosen, planet.state_at(at)


def _carry_facts(
    old: Planet, new: Planet
) -> tuple[Planet, tuple[EditWarning, ...], list[dict[str, Any]]]:
    """Put the DM's facts from ``old`` into a freshly run ``new`` planet where they can still
    happen. Returns the planet, the warnings of pinned events that could not, and a note for each
    fact that was dropped (with the reason)."""
    facts = carried_facts(old.events)
    if not facts:
        return new, (), []
    same_world = (
        old.config.template,
        old.config.seed,
        old.config.frequency,
        old.config.target_cells_per_region,
    ) == (
        new.config.template,
        new.config.seed,
        new.config.frequency,
        new.config.target_cells_per_region,
    )
    dropped: list[dict[str, Any]] = []
    deadline = time.monotonic() + CARRY_SECONDS
    for number, fact in enumerate(facts):
        note = {"time": fact.time, "kind": fact.kind.value, "text": fact.text[:200]}
        if not same_world:
            dropped.append({**note, "reason": "the world changed, so its regions are different"})
            continue
        if number >= MAX_CARRIED or time.monotonic() > deadline:
            dropped.append({**note, "reason": "too many pinned events to carry over at once"})
            continue
        try:  # (a fresh id: the new run's own events may already use the old one)
            new = insert_event(new, replace(fact, id=new_event_id(new)), mode="resimulate").project
        except ValueError as exc:  # (a ProjectError, or a stale pin the reducer refuses)
            dropped.append({**note, "reason": str(exc)[:300]})
    return new, warnings_in(new), dropped


def planet_router(root: Path) -> APIRouter:
    store = PlanetStore(root)
    router = APIRouter(prefix="/planets")

    @router.get("")
    def list_planets() -> dict[str, Any]:
        return {"planets": [store.describe(slug) for slug in store.slugs()]}

    @router.post("", status_code=201)
    def create_planet(body: PlanetBody) -> dict[str, Any]:
        if store.exists(body.slug):
            msg = f"a planet named {body.slug!r} already exists"
            raise ExistsError(msg)
        try:
            config = PlanetConfig(
                name=body.name,
                template=body.template,
                seed=body.seed,
                frequency=body.frequency,
                target_cells_per_region=body.target_cells_per_region,
                peoples=generated_peoples(body.peoples, body.seed),
                start_year=body.start_year,
                end_year=body.end_year,
            )
        except ValueError as exc:
            msg = "those planet settings are not valid"
            raise ProjectError(msg) from exc
        with store.lock(body.slug), store.heavy():
            planet = simulate_planet(config)
            store.create(body.slug, planet)
        return summary(body.slug, planet)

    @router.put("/{slug}")
    def update_planet(slug: Slug, body: PlanetUpdate) -> dict[str, Any]:
        """Change a planet's settings, peoples or rules and run its history again.

        The history is run afresh from the new settings, but the DM's facts (pinned events) are
        kept and re-applied wherever they can still happen. A different world (kind, seed, detail
        or region size) has different regions, so then every pin is dropped, and the response
        says how many. The ones that no longer fit are listed in ``dropped_pins``.
        """
        config = _parse_config(body.model_dump(mode="json"))
        if not store.exists(slug):
            raise NotFoundError(f"planet {slug!r}")
        with store.lock(slug):
            try:
                old: Planet | None = store.load(slug)
            except ProjectError:
                old = None  # (an unreadable planet can still be overwritten with fresh settings)
            if old is not None:  # (names are flavour anchored to place: they survive new settings)
                config = replace(config, region_names=old.config.region_names)
            with store.heavy():
                planet = simulate_planet(config)
                warnings: tuple[EditWarning, ...] = ()
                dropped: list[dict[str, Any]] = []
                if old is not None:
                    planet, warnings, dropped = _carry_facts(old, planet)
                store.replace(slug, planet)
        return {
            **summary(slug, planet),
            "edit_warnings": [warning_view(w) for w in warnings],
            "dropped_pins": dropped,
        }

    def edited(slug: str, change: Callable[[Planet], EditResult[Planet]]) -> dict[str, Any]:
        """Load, change and save one planet under its lock (as the flat routes' ``mutate``)."""
        with store.lock(slug):
            current = store.load(slug)  # (takes its own slot on a cache miss: never nest them)
            with store.heavy():
                result = change(current)
                store.replace(slug, result.project)
        return {
            **summary(slug, result.project),
            "edit_warnings": [warning_view(w) for w in result.warnings],
        }

    @router.post("/{slug}/hand", status_code=201)
    def hand_order(slug: Slug, body: HandBody) -> dict[str, Any]:
        """Order a disaster, war, alliance or the like at a moment; the future re-runs."""

        def change(p: Planet) -> EditResult[Planet]:
            event = order_event(
                p,
                new_event_id(p),
                body.order,
                body.time,
                actors=tuple(body.actors),
                region=body.region,
                disaster=body.disaster,
                severity=body.severity,
                gift=body.gift,
                name=body.name,
            )
            return insert_event(p, event, mode="resimulate")

        return edited(slug, change)

    @router.post("/{slug}/zone-preview")
    def preview_zone(slug: Slug, body: PlanetZonePreviewBody) -> dict[str, Any]:
        """The regions a painted area (sphere cells and/or picked regions) would turn into a dead
        zone; read-only, nothing is saved."""
        planet = store.load(slug)
        pm = planet.map
        if any(c >= len(pm.labels) for c in body.cells) or any(
            r >= len(pm.regions) for r in body.regions
        ):
            msg = "painted cells and regions must lie on the planet"
            raise ProjectError(msg)
        covered = set(regions_under(pm.labels, body.cells, body.min_cover)) | set(body.regions)
        return zone_preview_view(planet.region_names(), sorted(covered))

    @router.post("/{slug}/zones", status_code=201)
    def lay_zone(slug: Slug, body: ZoneBody) -> dict[str, Any]:
        """Lay or lift a dead zone from a year on (the future re-runs from there)."""

        def change(p: Planet) -> EditResult[Planet]:
            event = zone_event(
                p,
                new_event_id(p),
                body.action,
                body.time,
                body.regions,
                strength=body.strength,
                until=body.until,
                label=body.label,
            )
            return insert_event(p, event, mode="resimulate")

        return edited(slug, change)

    @router.patch("/{slug}/events/{event_id}")
    def patch_event(slug: Slug, event_id: str, body: EditBody) -> dict[str, Any]:
        return edited(slug, lambda p: edit_event(p, event_id, body.patch, mode=body.mode))

    @router.delete("/{slug}/events/{event_id}")
    def remove_event(slug: Slug, event_id: str, mode: Mode = "resimulate") -> dict[str, Any]:
        return edited(slug, lambda p: delete_event(p, event_id, mode=mode))

    @router.put("/{slug}/regions/{region}/name")
    def name_region(
        slug: Slug, region: Annotated[int, PathParam(ge=0, le=10**9)], body: RegionNameBody
    ) -> dict[str, Any]:
        """Name a region (a blank name restores the generated one). Names are flavour, so the
        history is not re-run."""
        with store.lock(slug):
            current = store.load(slug)
            renamed = current.rename_region(region, (body.name or "").strip() or None)
            store.replace(slug, renamed)
        return summary(slug, renamed)

    @router.post("/{slug}/reroll")
    def reroll_future(slug: Slug, body: RerollBody) -> dict[str, Any]:
        return edited(slug, lambda p: reroll(p, body.from_time, variant=body.variant))

    # Recent re-rolled futures, so scrubbing a previewed variant does not re-simulate on every
    # frame. Keyed by a digest of everything the re-roll reads, so an edit can never hit a stale
    # entry; in memory only, bounded, never saved.
    variant_lock = threading.Lock()
    variant_cache: OrderedDict[tuple[str, str, float, int], EditResult[Planet]] = OrderedDict()

    def rolled_variant(
        slug: str, planet: Planet, from_time: float, variant: int
    ) -> EditResult[Planet]:
        digest = hashlib.sha256(repr((planet.config, planet.events)).encode()).hexdigest()
        key = (slug, digest, from_time, variant)
        with variant_lock:  # (requests run on worker threads; never held across the re-roll)
            hit = variant_cache.get(key)
            if hit is not None:
                variant_cache.move_to_end(key)
                return hit
        with store.heavy():
            result = reroll(planet, from_time, variant=variant)
        with variant_lock:
            variant_cache[key] = result
            while len(variant_cache) > VARIANT_CACHE_SIZE:
                variant_cache.popitem(last=False)
        return result

    @router.post("/{slug}/variant-state")
    def variant_state(slug: Slug, body: VariantBody) -> dict[str, Any]:
        """The world at ``time`` in a re-rolled future (nothing is saved).

        The past before ``from_time`` is the real history; after it the dice change with
        ``variant``. To keep the variant, post the same ``from_time`` and ``variant`` to
        ``/reroll``.
        """
        planet = store.load(slug)
        other = rolled_variant(slug, planet, body.from_time, body.variant)
        with store.heavy():
            at, _, state = _replayed_until(other.project, body.time)
        return {
            **state_payload(other.project, state, at),
            "variant": body.variant,
            "from_time": body.from_time,
            "end_year": planet.config.end_year,
            "stats": timeline_stats(other.project, state, at),
            "warnings": len(other.warnings),
        }

    @router.post("/{slug}/compare")
    def compare_timelines(slug: Slug, body: CompareBody) -> dict[str, Any]:
        """The current history beside the same world re-rolled from the start (``variant``).

        Nothing is saved: pinned facts are kept, the dice change. To keep the other timeline,
        post the same ``variant`` to ``/reroll`` with ``from_time`` at the first year.
        """
        planet = store.load(slug)
        other = rolled_variant(slug, planet, planet.config.start_year, body.variant)
        with store.heavy():
            _, _, now_state = _replayed_until(planet, None)
            _, _, alt_state = _replayed_until(other.project, None)
            end = planet.config.end_year
            return {
                "variant": body.variant,
                "from_time": planet.config.start_year,
                "current": timeline_stats(planet, now_state, end),
                "alternate": timeline_stats(other.project, alt_state, end),
                "warnings": len(other.warnings),
            }

    @router.post("/new-peoples")
    def new_peoples(body: NewPeoplesBody) -> dict[str, Any]:
        """Randomly rolled peoples to add to a planet (nothing is saved; the client adds them to
        its settings). They avoid the ids and names already in use."""
        if len(body.existing_ids) != len(body.existing_names):
            msg = "existing_ids and existing_names must list the same peoples"
            raise ProjectError(msg)
        existing = tuple(
            People(id=i, name=n)
            for i, n in zip(body.existing_ids, body.existing_names, strict=True)
        )
        made = generated_peoples(body.count, body.seed, existing)
        return {"peoples": [TypeAdapter(People).dump_python(p, mode="json") for p in made]}

    @router.post("/preview")
    def preview_planet(body: PreviewBody) -> dict[str, Any]:
        """What a planet with these settings would look like (terrain and regions, no history).

        Nothing is saved; the new-planet dialog shows it while the settings are chosen.
        """
        try:
            config = PlanetConfig(
                name="preview",
                template=body.template,
                seed=body.seed,
                frequency=body.frequency,
                target_cells_per_region=body.target_cells_per_region,
            )
        except ValueError as exc:
            msg = "those planet settings are not valid"
            raise ProjectError(msg) from exc
        with store.heavy():
            cells, pm, raster = preview_world(config, PREVIEW_WIDTH, PREVIEW_HEIGHT)
            return {
                "width": PREVIEW_WIDTH,
                "height": PREVIEW_HEIGHT,
                "legend": [_terrain_name(int(t)) for t in Terrain],
                "terrain_rle": _rle(cells[raster]),
                "region_rle": _rle(pm.labels[raster]),
                "cells": int(cells.size),
                "land_cells": int((cells != Terrain.WATER).sum()),
                "region_count": len(pm.regions),
                "landmasses": len({r.landmass for r in pm.regions}),
            }

    @router.get("/{slug}")
    def get_planet(slug: Slug) -> dict[str, Any]:
        return summary(slug, store.load(slug))

    @router.delete("/{slug}", status_code=204)
    def delete_planet(slug: Slug, confirm: Annotated[str, Query()] = "") -> None:
        if confirm != slug:
            msg = "pass confirm=<planet name (its slug)> to delete a planet"
            raise ProjectError(msg)
        with store.lock(slug):
            store.delete(slug)

    @router.get("/{slug}/globe")
    def get_globe(slug: Slug) -> dict[str, Any]:
        planet = store.load(slug)
        with store.heavy():
            return globe_payload(planet)

    @router.get("/{slug}/state")
    def get_state(
        slug: Slug, time: Annotated[float | None, Query(allow_inf_nan=False)] = None
    ) -> dict[str, Any]:
        planet = store.load(slug)
        with store.heavy():
            at, _, state = _replayed_until(planet, time)
        return state_payload(planet, state, at)

    @router.get("/{slug}/events")
    def get_events(slug: Slug) -> dict[str, Any]:
        return events_payload(store.load(slug))

    @router.get("/{slug}/relations")
    def get_relations(
        slug: Slug,
        people: str | None = None,
        time: Annotated[float | None, Query(allow_inf_nan=False)] = None,
    ) -> dict[str, Any]:
        """Who has dealt with whom up to ``time``: wars, treaties, betrayals and trade routes."""
        planet = store.load(slug)
        if people is not None and people not in {p.id for p in planet.all_peoples()}:
            raise NotFoundError("people")
        with store.heavy():  # (replaying a long history costs real CPU)
            at, chosen, state = _replayed_until(planet, time)
        return {
            "time": at,
            "relations": [relation_view(r) for r in relations(chosen, state, people)],
        }

    @router.get("/{slug}/peoples/{people_id}/details")
    def get_people_details(
        slug: Slug,
        people_id: str,
        time: Annotated[float | None, Query(allow_inf_nan=False)] = None,
    ) -> dict[str, Any]:
        """A people's highlights and story as they stood at ``time`` (default: the end)."""
        planet = store.load(slug)
        if people_id not in {p.id for p in planet.all_peoples()}:
            raise NotFoundError("people")
        with store.heavy():
            at, chosen, state = _replayed_until(planet, time)
            return details_payload(planet, chosen, state, people_id, at)

    @router.get("/{slug}/notable")
    def get_notable(
        slug: Slug,
        time: Annotated[float | None, Query(allow_inf_nan=False)] = None,
    ) -> dict[str, Any]:
        """The key figures and the vassal ties as they stood at ``time`` (default: the end)."""
        planet = store.load(slug)
        with store.heavy():
            at, chosen, state = _replayed_until(planet, time)
            return notable_payload(planet, chosen, state, at)

    @router.get("/{slug}/regions/{region}/story")
    def get_region_story(
        slug: Slug,
        region: Annotated[int, PathParam(ge=0, le=10**9)],
        time: Annotated[float | None, Query(allow_inf_nan=False)] = None,
    ) -> dict[str, Any]:
        """Every event that concerns one region up to ``time`` (oldest first, names filled in)."""
        planet = store.load(slug)
        if region >= len(planet.map.regions):
            raise NotFoundError("region")
        at = planet.config.end_year if time is None else time
        at = max(planet.config.start_year, min(planet.config.end_year, at))
        chosen = [e for e in planet.ordered_events() if e.time <= at and touches_region(e, region)]
        shown = chosen[-MAX_STORY:]
        texts = render_events(planet, shown)
        return {
            "region": region,
            "time": at,
            "total": len(chosen),
            "events": [event_view(e, t) for e, t in zip(shown, texts, strict=True)],
        }

    @router.get("/{slug}/eras")
    def get_eras(slug: Slug) -> dict[str, Any]:
        """The named ages of the history, with legends."""
        return {"eras": era_views(store.load(slug))}

    def chronicle(slug: str) -> tuple[Planet, str]:
        """The planet's history as Markdown (deaths and holdings are read from its end)."""
        planet = store.load(slug)
        with store.heavy():
            _, _, state = _replayed_until(planet, None)
            deaths = {pid: s.as_of for pid, s in state.peoples.items() if not s.alive}
            return planet, export_markdown(planet, deaths, state)

    @router.get("/{slug}/export.md")
    def export_history(slug: Slug) -> Response:
        _, text = chronicle(slug)
        return Response(
            text,
            media_type="text/markdown; charset=utf-8",
            headers={"Content-Disposition": f'attachment; filename="{slug}-history.md"'},
        )

    @router.get("/{slug}/print.html")
    def print_history(slug: Slug) -> Response:
        """The chronicle as a print-ready page (open it and print, or save as PDF)."""
        planet, text = chronicle(slug)
        return Response(
            markdown_to_html(text, planet.config.name), media_type="text/html; charset=utf-8"
        )

    return router


__all__ = ["Event", "PlanetStore", "planet_router"]
