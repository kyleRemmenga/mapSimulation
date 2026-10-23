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

Order = Literal[
    "disaster",
    "war",
    "alliance",
    "break_alliance",
    "open_trade",
    "close_trade",
    "vassalize",
    "release_vassal",
    "extinction",
]
ORDERS: tuple[str, ...] = (
    "disaster",
    "war",
    "alliance",
    "break_alliance",
    "open_trade",
    "close_trade",
    "vassalize",
    "release_vassal",
    "extinction",
)

_PAIR_TEXT = {
    "war": ("war_declared", "The {a} declare war on the {b}."),
    "alliance": ("alliance", "The {a} and the {b} swear an alliance."),
    "break_alliance": ("treaty_broken", "The {a} break their alliance with the {b}."),
    "open_trade": ("trade", "The {a} and the {b} open a trade route."),
    "close_trade": ("trade", "The {a} and the {b} close their trade route."),
    "vassalize": ("vassal", "The {b} bow to the {a} and pay tribute."),
    "release_vassal": ("vassal", "The {a} release the {b} from vassalage."),
}
_ONE_PEOPLE_TEXT = "The {a} pass out of history."


def world_at(project: Project, time: float) -> tuple[SimContext, WorldState]:
    """The context and the world state after every event up to ``time``."""
    if not math.isfinite(time):
        msg = "time must be a finite number"
        raise ProjectError(msg)
    # Only the DM's peoples: replay creates the born ones from their events (state.extra_peoples),
    # so registering them here too would make a split's child "already exist".
    ctx = SimContext(project.region_map(), {p.id: p for p in project.peoples}, project.config.sim)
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

    Pair orders (war, alliance, break_alliance, open_trade, close_trade, vassalize,
    release_vassal) take the two peoples as ``actors`` (for a war: aggressor first; for a
    vassalage: suzerain first); an extinction takes one.
    A disaster takes a ``region``, a ``disaster`` kind (``DISASTER_TYPES``) and a ``severity``
    (0..1). The peoples must be known and alive and the order possible at that moment;
    otherwise ``ProjectError``.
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
    wanted = 1 if order == "extinction" else 2
    if len(actors) != wanted or len(set(actors)) != wanted:
        msg = f"this order needs {'one people' if wanted == 1 else 'two different peoples'}"
        raise ProjectError(msg)
    for pid in actors:
        if not state.knows(pid) or not state.is_alive(pid):
            msg = "both peoples must exist and be alive at that moment"
            raise ProjectError(msg)
    if order == "extinction":
        return Event(
            id=event_id,
            time=time,
            kind=EventKind.EXTINCTION,
            actors=actors,
            text=_ONE_PEOPLE_TEXT.format(a="{people:" + actors[0] + "}"),
        )
    kind, template = _PAIR_TEXT[order]
    payload: dict[str, JsonValue] = {}
    if kind == "trade":
        payload["action"] = "open" if order == "open_trade" else "close"
    a, b = actors
    if kind == "vassal":
        payload["action"] = "submit" if order == "vassalize" else "release"
        payload["reason"] = "dm" if order == "vassalize" else "freed"
        if order == "vassalize":
            refusal = state.submit_refusal(a, b)
            if refusal:
                raise ProjectError(refusal)
        elif state.suzerain_of(b) != a:
            msg = "that people is not a vassal of the first one at that moment"
            raise ProjectError(msg)
    return Event(
        id=event_id,
        time=time,
        kind=EventKind(kind),
        actors=actors,
        text=template.format(a="{people:" + a + "}", b="{people:" + b + "}"),
        payload=payload,
    )
