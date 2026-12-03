"""Views of a replayed world shared by the flat-project and planet routes.

Each takes the replayed ``WorldState`` (or the events) and returns plain JSON for the browser, so
both kinds of world are read through the same code.
"""

from collections.abc import Mapping, Sequence
from typing import Any

from pydantic import TypeAdapter

from cartulary.history import HistoryWorld, key_events, render_events, render_text
from cartulary.lore import (
    CAUSE_PHRASES,
    culture_history,
    epithet_of,
    faith_history,
    myths_of,
    places_founded,
    rulers_of,
    wars_of,
)
from cartulary.model import Event, EventKind
from cartulary.relations import Relation, relations
from cartulary.sim.state import Place, WorldState

_EVENT = TypeAdapter(Event)


def event_view(event: Event, text: str) -> dict[str, Any]:
    """An event as the browser gets it: its fields plus the text with names filled in."""
    view: dict[str, Any] = _EVENT.dump_python(event, mode="json")
    view["rendered"] = text
    return view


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
    regional: dict[str, list[int]] = {}  # provinces that have drifted into their own culture
    for region in sorted(state.regions_of.get(pid, ())):
        rid = state.regional_culture_of(region)
        if rid is not None:
            regional.setdefault(rid, []).append(region)
    return {
        "regional": [
            {"id": c, "name": state.cultures[c].name, "regions": rs} for c, rs in regional.items()
        ],
        "id": ident,
        "name": culture.name,
        "customs": list(culture.customs),
        "lineage": [{"id": c, "name": state.cultures[c].name} for c in state.lineage(ident)],
        "kindred": [p for p in others if state.kinship(pid, p) == 1.0],
        "related": [p for p in others if state.kinship(pid, p) == 0.5],
    }


def group_ref(pid: str, held: Mapping[str, str], names: Mapping[str, str]) -> dict[str, str] | None:
    """``{id, name}`` of the culture or faith ``pid`` holds in ``held``, or None."""
    ident = held.get(pid)
    return None if ident is None or ident not in names else {"id": ident, "name": names[ident]}


def scars_view(state: WorldState, at: float) -> dict[str, dict[str, Any]]:
    """The scars standing at ``at``, by region: a time-stamped trait laid over the terrain
    (``kind`` lake/rich/mountain/dead, ``from``, ``until`` or null for ever, ``strength``)."""
    standing = ((r, state.scar_at(r, at)) for r in sorted(state.scars))
    return {
        str(r): {"kind": s.kind, "from": s.since, "until": s.until, "strength": s.strength}
        for r, s in standing
        if s is not None
    }


def zone_preview_view(names: Sequence[str], regions: Sequence[int]) -> dict[str, Any]:
    """The regions a painted area would cover, with their names (read-only; nothing is saved)."""
    return {
        "regions": list(regions),
        "names": [names[r] if 0 <= r < len(names) else f"Region {r}" for r in regions],
    }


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
        "lineage": [{"id": f, "name": state.faiths[f].name} for f in state.faith_lineage(ident)],
        "followers": [p for p in others if state.bond(pid, p) == 1.0],
        "heretics": [p for p in others if state.bond(pid, p) == -1.0],
        "unbelievers": [p for p in others if state.bond(pid, p) == -0.5],
    }


def culture_faith_refs(state: WorldState, pid: str) -> dict[str, dict[str, str] | None]:
    """A people's ``culture`` and ``faith`` as ``{id, name}`` (or None), for colouring the map."""
    culture_names = {i: c.name for i, c in state.cultures.items()}
    faith_names = {i: f.name for i, f in state.faiths.items()}
    return {
        "culture": group_ref(pid, state.culture_of, culture_names),
        "faith": group_ref(pid, state.faith_of, faith_names),
    }


def details_payload(
    world: HistoryWorld,
    chosen: Sequence[Event],
    state: WorldState,
    people_id: str,
    at: float,
) -> dict[str, Any]:
    """A people's highlights and story as they stood at ``at`` (``chosen`` are the events up to it,
    ``state`` the world then): key events, wars, rulers, culture, faith, places and relations."""
    events = tuple(chosen)
    deaths = {pid: s.as_of for pid, s in state.peoples.items() if not s.alive}
    highlights = key_events(events, people_id)
    texts = render_events(world, highlights)
    people_names = {p.id: p.name for p in world.all_peoples()}
    gone = deaths.get(people_id)
    return {
        "people": people_id,
        "time": at,
        "key_events": [event_view(e, t) for e, t in zip(highlights, texts, strict=True)],
        "wars": wars_of(events, people_id, deaths),
        "rulers": rulers_of(events, people_id, gone),
        "culture": culture_view(state, people_id),
        "culture_history": culture_history(events, people_id, gone),
        "epithet": epithet_of(events, people_id, gone),
        "myths": [
            {**m, "text": render_text(str(m["text"]), peoples=people_names, regions=())}
            for m in myths_of(events, people_id, gone)
        ],
        "places": places_view(state, people_id, events),
        "faith": faith_view(state, people_id),
        "faith_history": faith_history(events, people_id, gone),
        "relations": [relation_view(r) for r in relations(events, state, people_id)],
    }


def notable_payload(
    world: HistoryWorld, chosen: Sequence[Event], state: WorldState, at: float
) -> dict[str, Any]:
    """The notable people and the vassal ties as they stood at ``at`` (``chosen`` are the events
    up to it, ``state`` the world then).

    ``figures``: every key figure (a gifted ruler) of every people, the reigning ones first, then
    the rest newest first: ``people``, ``id``, ``name``, ``title``, ``gift``, ``renown``, ``start``,
    ``end`` (None while reigning) and ``deeds``. ``vassalage``: the ties that stand now (``vassal``,
    ``suzerain``, ``since``) and the ``spells`` of vassalage there have been (``suzerain``,
    ``vassal``, ``start``, ``end`` None while it stands, and ``ended``: the reason it ended),
    oldest first. Folded from events on every read; nothing is stored.
    """
    events = tuple(chosen)
    # (the year each fallen people ended: its extinction or collapse event, not the state's
    # ``as_of``, which is only when it was last brought up to date)
    deaths = {pid: s.as_of for pid, s in state.peoples.items() if not s.alive}
    for event in events:
        if event.kind in (EventKind.EXTINCTION, EventKind.COLLAPSE) and event.actors:
            deaths[event.actors[0]] = event.time
    figures: list[dict[str, Any]] = []
    for people in world.all_peoples():
        figures.extend(
            {"people": people.id, **ruler}
            for ruler in rulers_of(events, people.id, deaths.get(people.id))
            if ruler["gift"] is not None
        )
    figures.sort(key=lambda f: (f["end"] is not None, -float(f["start"])))

    spells: list[dict[str, Any]] = []
    open_spell: dict[tuple[str, str], dict[str, Any]] = {}
    for event in events:
        if event.kind != EventKind.VASSAL or len(event.actors) < 2:
            continue
        suzerain, vassal = event.actors[0], event.actors[1]
        action, reason = event.payload.get("action"), event.payload.get("reason")
        if action == "submit":
            spell: dict[str, Any] = {
                "suzerain": suzerain,
                "vassal": vassal,
                "start": event.time,
                "end": None,
                "ended": None,
            }
            open_spell[(suzerain, vassal)] = spell
            spells.append(spell)
        elif action == "release" and (suzerain, vassal) in open_spell:
            closed = open_spell.pop((suzerain, vassal))
            closed["end"] = event.time
            closed["ended"] = reason if isinstance(reason, str) else None
    for (suzerain, vassal), spell in open_spell.items():
        if state.vassals.get(vassal, (None, 0.0))[0] != suzerain:  # (an extinction or collapse
            ends = [deaths[p] for p in (suzerain, vassal) if p in deaths]  # ended it, no event)
            spell["end"] = min(ends) if ends else at
            spell["ended"] = "extinction"
    return {
        "time": at,
        "figures": figures,
        "vassalage": {
            "ties": [
                {"vassal": v, "suzerain": s, "since": since}
                for v, (s, since) in sorted(state.vassals.items())
            ],
            "spells": spells,
        },
    }
