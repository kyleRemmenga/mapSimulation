"""Shared builders for simulation tests."""

import itertools
from dataclasses import replace

import numpy as np

from cartulary.mapgrid import Terrain, TerrainGrid
from cartulary.model import Event, EventKind, People, SimParams
from cartulary.regions import build_regions
from cartulary.sim.state import SimContext, WorldState

_ids = itertools.count(1)


def make_ctx(
    cells: np.ndarray | None = None,
    *,
    width: int = 12,
    height: int = 8,
    target: int = 8,
    peoples: tuple[People, ...] = (),
    params: SimParams | None = None,
    map_seed: int = 0,
    disasters: bool = False,
    splits: bool = False,
    vassals: bool = False,
    figures: bool = False,
) -> SimContext:
    """Build a simulation context. Disasters are off unless ``disasters=True`` so tests of other
    rules are not disturbed by volcanoes; the pinned reference run and the invariant checks
    over whole histories switch them on. Splitting (secession, civil war, collapse) is off the
    same way, so peoples stay the ones a test set up, unless ``splits=True``. So are vassals
    (a victor takes land, as ever), unless ``vassals=True``. Key figures are off too (no ruler is
    gifted) unless ``figures=True``."""
    if cells is None:
        cells = np.full((height, width), int(Terrain.PLAINS), dtype=np.uint8)
    regions = build_regions(TerrainGrid(cells), seed=map_seed, target_cells_per_region=target)
    chosen = params or SimParams()
    if not disasters:
        chosen = replace(chosen, disaster_rate=0.0)
    if not splits:
        chosen = replace(chosen, split_chance=0.0)
    if not vassals:
        chosen = replace(chosen, vassal_chance=0.0)
    if not figures:
        chosen = replace(chosen, figure_chance=0.0, figure_effect=0.0)
    return SimContext(regions, {p.id: p for p in peoples}, chosen)


def make_people(pid: str, **traits: float) -> People:
    return People(id=pid, name=pid.title(), **traits)  # type: ignore[arg-type]


def make_event(
    kind: EventKind,
    actors: tuple[str, ...] = (),
    *,
    time: float = 0.0,
    region: int | None = None,
    **payload: object,
) -> Event:
    return Event(
        id=f"t{next(_ids)}",
        time=time,
        kind=kind,
        actors=actors,
        region=region,
        payload=payload,  # type: ignore[arg-type]
    )


def replay(ctx: SimContext, events: tuple[Event, ...], start: float = 0.0) -> WorldState:
    state = WorldState(ctx, start)
    for event in events:
        state.apply(event)
    return state


def make_event_with(
    kind: EventKind, actors: tuple[str, ...], time: float, payload: dict[str, object]
) -> Event:
    """Like ``make_event`` but with an explicit payload dict (keys may be anything)."""
    return Event(
        id=f"t{next(_ids)}",
        time=time,
        kind=kind,
        actors=actors,
        payload=payload,  # type: ignore[arg-type]
    )
