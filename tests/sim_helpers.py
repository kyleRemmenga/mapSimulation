"""Shared builders for simulation tests."""

import itertools

import numpy as np

from mapsimulation.mapgrid import Terrain, TerrainGrid
from mapsimulation.model import Event, EventKind, People, SimParams
from mapsimulation.regions import build_regions
from mapsimulation.sim.state import SimContext, WorldState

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
) -> SimContext:
    if cells is None:
        cells = np.full((height, width), int(Terrain.PLAINS), dtype=np.uint8)
    regions = build_regions(TerrainGrid(cells), seed=map_seed, target_cells_per_region=target)
    return SimContext(regions, {p.id: p for p in peoples}, params or SimParams())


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
