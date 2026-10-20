"""The DM's hand: simple orders ("a flood here", "these two go to war") turned into events.

Adding an event by hand means writing every fact the reducer needs (a disaster's reach, its
casualties and ruins). ``order_event`` does that from the world as it stood at the chosen moment,
so the DM names only the intent. The result is an ordinary, unpinned ``Event`` for
``edit.insert_event``, which pins it and re-simulates the future from there; the order itself uses
no randomness, so the same project and order always give the same event.
"""

import math
from typing import Literal

from pydantic import JsonValue

from mapsimulation.model import Event, EventKind
from mapsimulation.project import Project, ProjectError
from mapsimulation.sim.engine import plan_disaster
from mapsimulation.sim.state import (
    DISASTER_TYPES,
    InvalidEventError,
    SimContext,
    WorldState,
    replay,
)

Order = Literal["disaster", "war", "alliance", "break_alliance", "open_trade", "close_trade"]
ORDERS: tuple[str, ...] = (
    "disaster",
    "war",
    "alliance",
    "break_alliance",
    "open_trade",
    "close_trade",
)

_PAIR_TEXT = {
    "war": ("war_declared", "The {a} declare war on the {b}."),
    "alliance": ("alliance", "The {a} and the {b} swear an alliance."),
    "break_alliance": ("treaty_broken", "The {a} break their alliance with the {b}."),
    "open_trade": ("trade", "The {a} and the {b} open a trade route."),
    "close_trade": ("trade", "The {a} and the {b} close their trade route."),
}


def world_at(project: Project, time: float) -> tuple[SimContext, WorldState]:
    """The context and the world state after every event up to ``time``."""
    if not math.isfinite(time):
        msg = "time must be a finite number"
        raise ProjectError(msg)
    ctx = SimContext(
        project.region_map(), {p.id: p for p in project.all_peoples()}, project.config.sim
    )
    events = [e for e in project.ordered_events() if e.time <= time]
    try:
        return ctx, replay(ctx, events, project.config.start_year)
    except InvalidEventError as exc:
        msg = f"the history does not replay cleanly: {exc}"
        raise ProjectError(msg) from exc


def order_event(
    project: Project,
    event_id: str,
    order: str,
    time: float,
    *,
    actors: tuple[str, ...] = (),
    region: int | None = None,
    disaster: str = "earthquake",
    severity: float = 0.5,
) -> Event:
    """Build the event for ``order`` at ``time`` (an unpinned DM event; the caller inserts it).

    Pair orders (war, alliance, break_alliance, open_trade, close_trade) take the two peoples as
    ``actors`` (for a war: aggressor first). A disaster takes a ``region`` and a ``disaster`` kind
    (``DISASTER_TYPES``) and ``severity`` (0..1). The peoples must be known and, for orders that
    need it, the order must be possible at that moment; otherwise ``ProjectError``.
    """
    if order not in ORDERS:
        msg = f"unknown order; choose one of {list(ORDERS)}"
        raise ProjectError(msg)
    ctx, state = world_at(project, time)
    if order == "disaster":
        if disaster not in DISASTER_TYPES:
            msg = f"unknown disaster; choose one of {list(DISASTER_TYPES)}"
            raise ProjectError(msg)
        if region is None or not 0 <= region < len(ctx.regions.regions):
            msg = "a disaster needs a region on the map"
            raise ProjectError(msg)
        if not math.isfinite(severity) or not 0.0 <= severity <= 1.0:
            msg = "severity must be between 0 and 1"
            raise ProjectError(msg)
        plan = plan_disaster(ctx, state, time, disaster, region, severity)
        return Event(
            id=event_id,
            time=time,
            kind=EventKind.DISASTER,
            actors=plan.actors,
            region=plan.region,
            text=plan.text,
            payload=plan.payload,
        )
    if len(actors) != 2 or actors[0] == actors[1]:
        msg = "this order needs two different peoples"
        raise ProjectError(msg)
    for pid in actors:
        if not state.knows(pid) or not state.is_alive(pid):
            msg = "both peoples must exist and be alive at that moment"
            raise ProjectError(msg)
    kind, template = _PAIR_TEXT[order]
    payload: dict[str, JsonValue] = {}
    if kind == "trade":
        payload["action"] = "open" if order == "open_trade" else "close"
    a, b = actors
    return Event(
        id=event_id,
        time=time,
        kind=EventKind(kind),
        actors=actors,
        text=template.format(a="{people:" + a + "}", b="{people:" + b + "}"),
        payload=payload,
    )
