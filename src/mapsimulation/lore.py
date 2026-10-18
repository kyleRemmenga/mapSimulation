"""Lore: why wars are fought and what they are called. Flavour only, never a decision.

Everything here is a pure function of its inputs; the only randomness is an ``rng`` the caller
passes in, and the engine hands over its dedicated *lore* stream (seeded ``f"{seed}:lore"``), never
the stream that drives the simulation's decisions. Adding or rewording lore therefore changes the
text and payload of events but never who fights whom, when, or how it ends.

Lore is stored in event payloads (``war_name``, ``cause``, ``battle``) so it survives edits;
readers must tolerate its absence (a DM-written war has none, nor does an old project).
"""

import random
from collections.abc import Iterable, Mapping, Sequence
from itertools import islice
from typing import cast

from mapsimulation.model import Event, EventKind, People

# Why a war began, from most to least specific. ``ally_call`` and ``secession`` are never chosen by
# ``war_cause``: the engine sets them where an ally answers a call or rebels rise.
CAUSES: tuple[str, ...] = (
    "betrayal",
    "grudge",
    "sea_rivalry",
    "glory",
    "conquest",
    "border",
    "ally_call",
    "secession",
)

# Plain-text reasons (no placeholders, so they stay true after a rename), shown with a declaration.
CAUSE_PHRASES: dict[str, str] = {
    "betrayal": "to punish a broken oath",
    "grudge": "to avenge an earlier defeat",
    "sea_rivalry": "to rule the waters between them",
    "glory": "in search of glory",
    "conquest": "to widen their borders",
    "border": "over a disputed border",
    "ally_call": "in answer to the call of an ally",
    "secession": "to hold the realm together",
}

MAX_NAME = (
    120  # longest war or battle name kept; lore is optional, so longer is dropped, not an error
)
LOOKBACK = 2000  # how many recent events ``war_cause`` reads (a grudge fades from memory)

_GLORY = 0.7  # belligerence at or above this makes a people fight for renown
_CONQUEST = 0.7  # ambition at or above this makes it fight for land

_WAR_NAMES: dict[str, tuple[str, ...]] = {
    "betrayal": (
        "War of the Broken Oath",
        "Oathbreakers' War",
        "War of the Shattered Pact",
        "War of the False Alliance",
        "War of Black Banners",
    ),
    "grudge": (
        "War of Vengeance",
        "Reckoning War",
        "War of Ashes Remembered",
        "Avengers' War",
        "War of the Unforgotten Dead",
    ),
    "sea_rivalry": (
        "War of the Narrow Sea",
        "Tide War",
        "War of the Black Sails",
        "War of the Salt Road",
        "Ironwave War",
    ),
    "glory": (
        "War of the Gilded Spear",
        "War of Laurels",
        "War of the Red Dawn",
        "Banner War",
        "War of Songs and Steel",
    ),
    "conquest": (
        "War of Widening Borders",
        "Great Reach War",
        "War of the Hungry Crown",
        "War of the Long Shadow",
        "Iron Harvest War",
    ),
    "border": (
        "Border War",
        "War of the Marches",
        "War of the Boundary Stones",
        "Frontier War",
        "War of the Contested Hills",
    ),
    "ally_call": (
        "War of the Sworn Allies",
        "War of Answered Calls",
        "War of Many Banners",
    ),
    "secession": (
        "War of Severance",
        "Brothers' War",
        "Revolt of the Provinces",
        "War of the Broken Crown",
        "Sundering War",
    ),
}

_BATTLES: tuple[str, ...] = (
    "the Battle of the Red Ford",
    "the Battle of Ashgate",
    "the Siege of the Grey Tower",
    "the Battle of Hollow Field",
    "the Battle of the Three Rivers",
    "the Siege of Stonewatch",
    "the Battle of Crow's Moor",
    "the Battle of the Burning Pass",
    "the Siege of the White Walls",
    "the Battle of Winter's End",
    "the Battle of the Last Bridge",
    "the Battle of Thorn Hill",
)

_ORDINALS = ("Second", "Third", "Fourth", "Fifth", "Sixth", "Seventh", "Eighth", "Ninth", "Tenth")


def clean_name(value: object) -> str | None:
    """``value`` if it is a sensible war or battle name (non-empty text, not huge), else None.

    Lore comes from event payloads a DM may have edited, or an older project, so every reader
    goes through this rather than trusting the type.
    """
    return value if isinstance(value, str) and 0 < len(value) <= MAX_NAME else None


def clean_battle(value: object) -> dict[str, str | int] | None:
    """A battle payload reduced to ``{name, region?}``, or None if it has no usable name."""
    if not isinstance(value, dict):
        return None
    battle = cast("Mapping[str, object]", value)
    name = clean_name(battle.get("name"))
    if name is None:
        return None
    region = battle.get("region")
    if isinstance(region, int) and not isinstance(region, bool):
        return {"name": name, "region": region}
    return {"name": name}


def war_cause(
    aggressor: People,
    defender: str,
    recent: Iterable[Event],
    *,
    by_sea: bool,
) -> str:
    """Why ``aggressor`` attacks ``defender``, from their shared past and the aggressor's nature.

    Order of precedence: a betrayal by the defender, a defeat the aggressor wants to avenge, a
    sea rivalry, then the aggressor's temperament (belligerent: glory; ambitious: conquest), and
    finally a plain border dispute. Pure and deterministic (no randomness).

    ``recent`` is the history *newest first* (only the last ``LOOKBACK`` events are read).
    """
    pair = {aggressor.id, defender}
    for event in islice(recent, LOOKBACK):
        if set(event.actors) != pair:
            continue
        if event.kind == EventKind.TREATY_BROKEN:
            if event.payload.get("reason") == "betrayal" and event.actors[0] == defender:
                return "betrayal"
            continue  # a lapsed or wartime treaty end says nothing about blame
        if event.kind == EventKind.WAR_ENDED:
            if event.payload.get("loser") == aggressor.id:
                return "grudge"
            break  # the last war is the one that matters; it gave no grievance
    if by_sea:
        return "sea_rivalry"
    if aggressor.belligerence >= _GLORY:
        return "glory"
    if aggressor.ambition >= _CONQUEST:
        return "conquest"
    return "border"


def war_name(rng: random.Random, cause: str, taken: set[str]) -> str:
    """A name for a war with ``cause`` that is not in ``taken`` (which it then joins).

    A name used before gets an ordinal ("Second Border War"), so no two wars of a run share one.
    """
    base = rng.choice(_WAR_NAMES.get(cause) or _WAR_NAMES["border"])
    name, count = base, 1
    while name in taken:
        count += 1
        name = f"{_ORDINALS[count - 2] if count - 2 < len(_ORDINALS) else f'{count}th'} {base}"
    taken.add(name)
    return name


def battle_name(rng: random.Random) -> str:
    """A name for the deciding battle of a war ("the Battle of the Red Ford")."""
    return rng.choice(_BATTLES)


def the(name: str) -> str:
    """ "the War of X" from a stored war name (names are kept without the article)."""
    return f"the {name}"


def lore_of(payload: Mapping[str, object]) -> dict[str, str]:
    """The war name, cause and cause phrase a war event's payload carries, if any (plain text)."""
    found: dict[str, str] = {}
    name = clean_name(payload.get("war_name"))
    if name:
        found["name"] = name
    cause = payload.get("cause")
    if isinstance(cause, str) and cause in CAUSES:
        found["cause"] = cause
        found["cause_text"] = CAUSE_PHRASES[cause]
    return found


def wars_of(events: Sequence[Event], people_id: str) -> list[dict[str, object]]:
    """Every war ``people_id`` fought, one record per war pairing, in order of declaration.

    A record carries the opposing people, the years it began and ended, the war's name and cause
    when the events carry them, and, once it has ended, the outcome, winner, deciding battle and
    land taken. A war still running has no ``ended``; one ended by a combatant dying out is closed
    with outcome ``"extinction"`` (a collapse that leaves the parent with no land is not seen
    here). Folded from the events alone (nothing stored): declared wars open a record,
    ``war_ended`` closes the one that pair has open, and a rebels' civil-war split opens one too.
    """
    records: list[dict[str, object]] = []
    open_by_pair: dict[frozenset[str], dict[str, object]] = {}
    for event in events:
        if event.kind == EventKind.EXTINCTION:  # a people dying out ends every war it was in
            for key in [k for k in open_by_pair if event.actors[0] in k]:
                record = open_by_pair.pop(key)
                record["ended"] = event.time
                record["outcome"] = "extinction"
                record["ended_by"] = event.actors[0]
            continue
        if people_id not in event.actors or len(event.actors) != 2:
            continue
        key = frozenset(event.actors)
        payload = event.payload
        civil = event.kind == EventKind.SPLIT and payload.get("cause") == "civil_war"
        if event.kind == EventKind.WAR_DECLARED or civil:
            aggressor, defender = event.actors if not civil else (event.actors[1], event.actors[0])
            other = defender if aggressor == people_id else aggressor
            record: dict[str, object] = {
                "event": event.id,
                "started": event.time,
                "ended": None,
                "against": other,
                "aggressor": aggressor,
                "civil_war": civil,
                "intervention": bool(payload.get("intervention")),
                **lore_of(payload),
            }
            if civil:
                record["cause"] = "secession"
                record["cause_text"] = CAUSE_PHRASES["secession"]
            records.append(record)
            open_by_pair[key] = record
        elif event.kind == EventKind.WAR_ENDED:
            opened: dict[str, object] | None = open_by_pair.pop(key, None)
            if opened is None:  # (a war declared before the history we were given, or never)
                opened = {
                    "event": event.id,
                    "started": None,
                    "against": next(a for a in event.actors if a != people_id),
                    "aggressor": event.actors[0],
                    "civil_war": False,
                    "intervention": False,
                }
                records.append(opened)
            record = opened
            record["ended"] = event.time
            record["end_event"] = event.id
            record["outcome"] = payload.get("outcome")
            record["winner"] = payload.get("winner")
            name = clean_name(payload.get("war_name"))
            if name and "name" not in record:
                record["name"] = name
            battle = clean_battle(payload.get("battle"))
            if battle:
                record["battle"] = battle
            taken = payload.get("regions_taken")
            record["regions_taken"] = len(taken) if isinstance(taken, list) else 0
    return records
