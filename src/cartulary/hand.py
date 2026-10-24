"""The DM's hand: simple orders ("a flood here", "these two go to war") turned into events.

Adding an event by hand means writing every fact the reducer needs (a disaster's reach, its
casualties and ruins). ``order_event`` does that from the world as it stood at the chosen moment,
so the DM names only the intent. The result is an ordinary, unpinned ``Event`` for
``edit.insert_event``, which pins it and re-simulates the future from there; the order itself uses
no randomness, so the same project and order always give the same event.
"""

import math
import random
from typing import Literal

from pydantic import JsonValue

from cartulary import lore
from cartulary.edit import EditableWorld
from cartulary.model import Event, EventKind
from cartulary.project import ProjectError
from cartulary.sim.engine import plan_disaster
from cartulary.sim.state import (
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
    "crown_figure",
    "end_figure",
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
    "crown_figure",
    "end_figure",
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
_DM_RENOWN = 0.8  # the renown of a figure the DM crowns
_ONE_PEOPLE_ORDERS = ("extinction", "crown_figure", "end_figure")


def world_at(project: EditableWorld, time: float) -> tuple[SimContext, WorldState]:
    """The context and the world state after every event up to ``time``."""
    if not math.isfinite(time):
        msg = "time must be a finite number"
        raise ProjectError(msg)
    # (only the DM's peoples: replay creates the born ones from their events, so registering them
    # here too would make a split's child "already exist")
    ctx = project.edit_context()
    events = [e for e in project.ordered_events() if e.time <= time]
    try:
        return ctx, replay(ctx, events, project.start_year)
    except InvalidEventError as exc:
        msg = f"the history does not replay cleanly: {exc}"
        raise ProjectError(msg) from exc


def order_event(
    project: EditableWorld,
    event_id: str,
    order: str,
    time: float,
    *,
    actors: tuple[str, ...] = (),
    region: int | None = None,
    disaster: str = "earthquake",
    severity: float = 0.5,
    gift: str | None = None,
    name: str | None = None,
) -> Event:
    """Build the event for ``order`` at ``time`` (an unpinned DM event; the caller inserts it).

    Pair orders (war, alliance, break_alliance, open_trade, close_trade, vassalize,
    release_vassal) take the two peoples as ``actors`` (for a war: aggressor first; for a
    vassalage: suzerain first); an extinction takes one, and so do the figure orders:
    ``crown_figure`` crowns a key figure (a ruler with a ``gift`` from ``lore.GIFTS``, and a
    ``name`` if given, else one made from the people's culture) and ``end_figure`` replaces the
    sitting key figure with an ordinary heir.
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
    wanted = 1 if order in _ONE_PEOPLE_ORDERS else 2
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
    if order in ("crown_figure", "end_figure"):
        return _figure_event(project, state, event_id, order, time, actors[0], gift, name)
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


def _figure_event(
    project: EditableWorld,
    state: WorldState,
    event_id: str,
    order: str,
    time: float,
    pid: str,
    gift: str | None,
    name: str | None,
) -> Event:
    """A ``succession`` that crowns a key figure, or ends the sitting one with an ordinary heir.

    No dice: the name and epithet come from a generator seeded by the event's own id.
    """
    sitting = state.rulers.get(pid)
    if order == "crown_figure":
        if gift not in lore.GIFTS:
            msg = f"a key figure needs a gift: choose one of {list(lore.GIFTS)}"
            raise ProjectError(msg)
    else:
        if sitting is None or sitting.gift is None:
            msg = "that people has no key figure on the throne at that moment"
            raise ProjectError(msg)
        gift = None
    rng = random.Random(f"hand:{event_id}")  # noqa: S311  (lore only, seeded by the event's id)
    taken: dict[str, int] = {}
    for event in project.ordered_events():  # (regnal numbers continue the people's own)
        figure = event.payload.get("figure")
        if (
            event.kind == EventKind.SUCCESSION
            and event.actors[:1] == (pid,)
            and isinstance(figure, dict)
            and isinstance(figure.get("name"), str)
        ):
            taken[str(figure["name"])] = taken.get(str(figure["name"]), 0) + 1
    culture = state.culture_of.get(pid)
    voice = state.lineage(culture) if culture else [pid]
    if name is not None and order == "crown_figure":
        chosen = lore.clean_name(name.strip())
        if chosen is None:
            msg = "the figure's name must be short text"
            raise ProjectError(msg)
        number = taken.get(chosen, 0) + 1
    else:
        chosen, number = lore.figure_name(rng, voice, taken)
    if number > 999:
        msg = "that name has been used too many times; choose another"
        raise ProjectError(msg)
    figure_payload: dict[str, JsonValue] = {"id": f"fig-{event_id}", "name": chosen}
    if number > 1:
        figure_payload["number"] = number
    if gift is not None:
        figure_payload["epithet"] = lore.gift_epithet(rng, gift)
        figure_payload["gift"] = gift
        figure_payload["renown"] = _DM_RENOWN
    else:
        figure_payload["epithet"] = lore.epithet_for(rng, state.person(pid))
    title = lore.figure_title(figure_payload)
    payload: dict[str, JsonValue] = {"figure": figure_payload, "reason": "heir"}
    if sitting is not None:
        payload["predecessor"] = sitting.id
    who = "{people:" + pid + "}"
    if gift is not None:
        text = f"{title}, {lore.GIFT_NOUNS[gift]}, takes the rule of the {who}."
    else:
        text = f"{title} takes the rule of the {who} after a great reign."
    return Event(
        id=event_id,
        time=time,
        kind=EventKind.SUCCESSION,
        actors=(pid,),
        text=text,
        payload=payload,
    )
