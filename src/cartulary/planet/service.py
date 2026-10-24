"""A planet as a saved thing: its settings and its events. Everything else is derived.

Like a flat project, a planet stores only what cannot be recomputed (its settings and the history
the simulation produced). The sphere, terrain, regions and world state are rebuilt from the
settings and replayed from the events, so a saved planet can never disagree with its own history.
"""

import json
import random
from collections.abc import Sequence
from dataclasses import dataclass, replace
from functools import cached_property, lru_cache
from pathlib import Path
from typing import Annotated, Any

import numpy as np
from numpy.typing import NDArray
from pydantic import Field, TypeAdapter, ValidationError, model_validator
from pydantic.dataclasses import dataclass as pydantic_dataclass

from cartulary.mapgen import Template
from cartulary.model import (
    _STRICT_SHAPE,  # pyright: ignore[reportPrivateUsage]
    Event,
    Name,
    People,
    SimParams,
    derived_peoples,
    scaled_sea,
)
from cartulary.planet.names import (
    PlanetRegionName,
    anchor_for,
    orphaned,
    resolve_names,
    resolve_region,
)
from cartulary.planet.regions import PlanetMap, build_planet_regions
from cartulary.planet.render import cell_raster
from cartulary.planet.sphere import Sphere, make_sphere
from cartulary.planet.terrain import generate_planet_terrain
from cartulary.project import ProjectError, region_ids
from cartulary.sim.engine import simulate
from cartulary.sim.setup import assign_homes, generate_peoples
from cartulary.sim.state import InvalidEventError, SimContext, WorldState, replay
from cartulary.storage import MAX_JSON_BYTES

PLANET_FILE = "planet.json"
SCHEMA_VERSION = 4
# Schema 3 added ``sim.figure_chance`` and ``sim.figure_effect`` (key figures). A schema 2 file with
# its own stored ``sim`` keeps the rules it was made under (both 0); one with no ``sim`` (the
# defaults) takes the current defaults, like any new planet. Schema 4 added ``sim.scar_effect``
# (meteor scars), handled the same way for files of schema 2 and 3.
READABLE_VERSIONS = (2, 3, SCHEMA_VERSION)
RASTER_WIDTH, RASTER_HEIGHT = 720, 360
MAX_SPAN_YEARS = 5_000
MAX_PEOPLES = 24
MAX_EVENTS = 200_000
MAX_REGION_NAMES = 2_000


@pydantic_dataclass(frozen=True, config=_STRICT_SHAPE)
class PlanetConfig:
    name: Name
    template: Template = Template.CONTINENT
    seed: Annotated[int, Field(ge=0, lt=2**63)] = 0
    frequency: Annotated[int, Field(ge=4, le=48)] = 24  # 10 f^2 + 2 cells
    target_cells_per_region: Annotated[int, Field(ge=4, le=400)] = 40
    # the starting peoples, as the DM left them (generated ones become ordinary entries, editable)
    peoples: Annotated[tuple[People, ...], Field(min_length=1, max_length=MAX_PEOPLES)] = ()
    start_year: Annotated[float, Field(allow_inf_nan=False, ge=-1e6, le=1e6)] = 0.0
    end_year: Annotated[float, Field(allow_inf_nan=False, ge=-1e6, le=1e6)] = 1000.0
    sim: SimParams | None = None  # None: the defaults, with a sea range that fits this planet
    # the DM's region names, each anchored to a point on the sphere (see planet.names); flavour only
    region_names: Annotated[tuple[PlanetRegionName, ...], Field(max_length=MAX_REGION_NAMES)] = ()

    @model_validator(mode="after")
    def _distinct_peoples(self) -> "PlanetConfig":
        ids = [p.id for p in self.peoples]
        names = [p.name.casefold() for p in self.peoples]
        if len(set(ids)) != len(ids) or len(set(names)) != len(names):
            msg = "every people needs its own id and name"
            raise ValueError(msg)
        if any(p.origin == "split" for p in self.peoples):
            msg = "peoples born of a split live in the history, not in the settings"
            raise ValueError(msg)
        return self

    def params(self) -> SimParams:
        return self.sim or scaled_sea(SimParams(), 5 * self.frequency)


@dataclass(frozen=True, eq=False)
class Planet:
    config: PlanetConfig
    sphere: Sphere
    cells: NDArray[np.uint8]
    map: PlanetMap
    peoples: tuple[People, ...]  # the starting peoples; those born in the history come from events
    events: tuple[Event, ...]

    @cached_property
    def context(self) -> SimContext:
        return SimContext(self.map, {p.id: p for p in self.peoples}, self.config.params())

    def all_peoples(self) -> tuple[People, ...]:
        return (*self.peoples, *derived_peoples(self.events))

    # ---- what editing needs (see ``edit.EditableWorld``) ----------------------------------

    @property
    def start_year(self) -> float:
        return self.config.start_year

    @property
    def end_year(self) -> float:
        return self.config.end_year

    @property
    def seed(self) -> int:
        return self.config.seed

    def ordered_events(self) -> tuple[Event, ...]:
        """Events in chronological order (stable for equal times)."""
        return tuple(sorted(self.events, key=lambda e: e.time))

    # ---- what reading a history needs (see ``history.HistoryWorld``) -----------------------

    @cached_property
    def _names(self) -> tuple[str, ...]:
        return resolve_names(self.map, self.config.seed, self.config.region_names)

    def region_names(self) -> tuple[str, ...]:
        """Display name of every region: the DM's names over generated ones."""
        return self._names

    def orphaned_region_names(self) -> tuple[PlanetRegionName, ...]:
        """DM names whose spot is now sea (kept, but naming nothing right now)."""
        return orphaned(self.map, self.config.region_names)

    def rename_region(self, region: int, name: str | None) -> "Planet":
        """Name ``region`` (``None`` restores its generated name). Flavour: events are untouched."""
        if not 0 <= region < len(self.map.regions):
            msg = f"region {region} does not exist on this planet"
            raise ProjectError(msg)
        kept = tuple(o for o in self.config.region_names if resolve_region(self.map, o) != region)
        if name is not None:
            lat, lon = anchor_for(self.map, region)
            try:
                kept = (*kept, PlanetRegionName(lat, lon, name))
            except ValueError as exc:
                msg = "that is not a valid region name"
                raise ProjectError(msg) from exc
        try:
            config = replace(self.config, region_names=kept)
        except ValueError as exc:
            msg = "too many region names; reset some or remove orphaned ones"
            raise ProjectError(msg) from exc
        return replace(self, config=config)

    def layout_status(self) -> str:
        # (the regions are rebuilt from the settings and checked against the saved fingerprint on
        # load, so the history can never refer to a different layout)
        return "ok"

    def region_map(self) -> PlanetMap:
        return self.map

    def edit_context(self) -> SimContext:
        # (a planet's regions are rebuilt from its settings and checked against the saved layout
        # fingerprint on load, so its history can never refer to a different layout)
        return self.context

    def with_events(self, events: Sequence[Event]) -> "Planet":
        count = len(self.map.regions)
        for event in events:  # (as a flat project: every region id must exist on this planet)
            if any(region >= count for region in region_ids(event)):
                msg = f"event {event.id} refers to a region this planet does not have"
                raise ProjectError(msg)
        return replace(self, events=tuple(events))

    def state_at(self, time: float) -> WorldState:
        """The world after every event up to ``time``."""
        upto = [e for e in self.events if e.time <= time]
        try:
            return replay(self.context, upto, self.config.start_year)
        except InvalidEventError as exc:
            msg = "the planet's history does not replay cleanly"
            raise ProjectError(msg) from exc


@lru_cache(maxsize=4)
def _geometry(
    template: Template, seed: int, frequency: int, target: int
) -> tuple[Sphere, NDArray[np.uint8], PlanetMap]:
    sphere = make_sphere(frequency)
    cells = generate_planet_terrain(template, sphere, seed)
    return (
        sphere,
        cells,
        build_planet_regions(sphere, cells, seed=seed, target_cells_per_region=target),
    )


@lru_cache(maxsize=6)
def _raster(
    template: Template, seed: int, frequency: int, target: int, width: int, height: int
) -> NDArray[np.int32]:
    sphere = _geometry(template, seed, frequency, target)[0]
    return cell_raster(sphere, width, height)


def raster_of(planet: Planet) -> NDArray[np.int32]:
    """The cell under each pixel of the planet's equirectangular raster (cached per geometry)."""
    c = planet.config
    return _raster(
        c.template, c.seed, c.frequency, c.target_cells_per_region, RASTER_WIDTH, RASTER_HEIGHT
    )


def preview_world(
    config: PlanetConfig, width: int, height: int
) -> tuple[NDArray[np.uint8], PlanetMap, NDArray[np.int32]]:
    """A planet's terrain, regions and a ``width`` x ``height`` raster, with no history: what the
    new-planet dialog shows while the settings are still being chosen."""
    _, cells, pm = _geometry(
        config.template, config.seed, config.frequency, config.target_cells_per_region
    )
    raster = _raster(
        config.template,
        config.seed,
        config.frequency,
        config.target_cells_per_region,
        width,
        height,
    )
    return cells, pm, raster


def generated_peoples(
    count: int, seed: int, existing: tuple[People, ...] = ()
) -> tuple[People, ...]:
    """``count`` new randomly rolled peoples (deterministic for ``seed``), none sharing an id or
    name with ``existing``."""
    return generate_peoples(
        count, existing, random.Random(f"{seed}:planet-peoples:{len(existing)}")
    )


def build_planet(config: PlanetConfig, events: tuple[Event, ...] = ()) -> Planet:
    if config.end_year < config.start_year:
        msg = "the end year must not be before the start year"
        raise ProjectError(msg)
    if config.end_year - config.start_year > MAX_SPAN_YEARS:
        msg = f"the simulated span is limited to {MAX_SPAN_YEARS:,} years"
        raise ProjectError(msg)
    sphere, cells, pm = _geometry(
        config.template, config.seed, config.frequency, config.target_cells_per_region
    )
    homes = [p.home_region for p in config.peoples if p.home_region is not None]
    if any(h >= len(pm.regions) for h in homes) or len(set(homes)) != len(homes):
        msg = "a homeland must be a different region of this planet for each people"
        raise ProjectError(msg)
    return Planet(config, sphere, cells, pm, config.peoples, events)


def simulate_planet(config: PlanetConfig) -> Planet:
    """Build a planet and run its history from the start year to the end year."""
    planet = build_planet(config)
    ctx = planet.context
    homes = assign_homes(planet.peoples, ctx, random.Random(f"{config.seed}:homes"))
    result = simulate(
        ctx,
        homes,
        rng=random.Random(f"{config.seed}:sim"),
        disaster_rng=random.Random(f"{config.seed}:disasters"),
        lore_rng=random.Random(f"{config.seed}:lore"),
        fate_rng=random.Random(f"{config.seed}:fate"),
        start=config.start_year,
        end=config.end_year,
    )
    return replace(planet, events=result.events)


# ---- saving ----------------------------------------------------------------------------------

_CONFIG = TypeAdapter(PlanetConfig)
_EVENTS = TypeAdapter(tuple[Event, ...])


def save_planet(planet: Planet, folder: Path) -> None:
    folder.mkdir(parents=True, exist_ok=True)
    document: dict[str, Any] = {
        "schema_version": SCHEMA_VERSION,
        "config": _CONFIG.dump_python(planet.config, mode="json"),
        # (region ids in the events only mean something on this exact layout: see load_planet)
        "layout": planet.map.fingerprint(),
        "events": _EVENTS.dump_python(planet.events, mode="json"),
    }
    encoded = json.dumps(document)
    if len(encoded) > MAX_JSON_BYTES:  # a file we could not load again would brick the planet
        msg = f"the planet is too large to save ({len(encoded):,} bytes; limit {MAX_JSON_BYTES:,})"
        raise ProjectError(msg)
    target = folder / PLANET_FILE
    temp = folder / f"{PLANET_FILE}.tmp"
    temp.write_text(encoded, encoding="utf-8")
    temp.replace(target)


def load_planet(folder: Path) -> Planet:
    path = folder / PLANET_FILE
    try:
        document = json.loads(path.read_text(encoding="utf-8"))
        version = document["schema_version"]
        if version not in READABLE_VERSIONS:
            msg = (
                f"unsupported planet file version {version!r} (an older version made it; "
                "it cannot be opened, but it can be deleted)"
            )
            raise ProjectError(msg)
        if version < SCHEMA_VERSION and isinstance(document["config"].get("sim"), dict):
            added = ("figure_chance", "figure_effect") if version == 2 else ()
            for name in (*added, "scar_effect"):
                document["config"]["sim"].setdefault(name, 0.0)
        # (JSON mode: strict validation wants strings for enums and lists for tuples)
        config = _CONFIG.validate_json(json.dumps(document["config"]))
        events = _EVENTS.validate_json(json.dumps(document["events"]))
        layout = document["layout"]
    except ProjectError:
        raise
    except (OSError, ValueError, KeyError, TypeError, ValidationError) as exc:
        msg = "the planet file could not be read"
        raise ProjectError(msg) from exc
    if len(events) > MAX_EVENTS:
        msg = "the planet file holds too many events"
        raise ProjectError(msg)
    planet = build_planet(config, tuple(events))
    if layout != planet.map.fingerprint():
        msg = (
            "this planet was made with a different version of the generator, so its regions no "
            "longer match its history; it cannot be opened (re-create it with the same settings)"
        )
        raise ProjectError(msg)
    return planet
