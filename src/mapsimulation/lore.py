"""Lore: why wars are fought, what they are called, and who rules. Flavour only, never a decision.

Everything here is a pure function of its inputs; the only randomness is an ``rng`` the caller
passes in, and the engine hands over its dedicated *lore* stream (seeded ``f"{seed}:lore"``), never
the stream that drives the simulation's decisions. Adding or rewording lore therefore changes the
text and payload of events but never who fights whom, when, or how it ends.

Lore is stored in event payloads (``war_name``, ``cause``, ``battle``) so it survives edits;
readers must tolerate its absence (a DM-written war has none, nor does an old project). Rulers
are the one lore that is its own event kind (``succession``), so the DM can edit and pin them.
"""

import hashlib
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


def clean_commander(value: object) -> dict[str, str | bool] | None:
    """A commander payload reduced to ``{name, ruler, figure?}``, or None if it has no name."""
    if not isinstance(value, dict):
        return None
    commander = cast("Mapping[str, object]", value)
    name = clean_name(commander.get("name"))
    if name is None:
        return None
    found: dict[str, str | bool] = {"name": name, "ruler": commander.get("ruler") is True}
    figure = commander.get("figure")
    if isinstance(figure, str) and len(figure) <= MAX_NAME:
        found["figure"] = figure
    return found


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


def wars_of(
    events: Sequence[Event], people_id: str, deaths: Mapping[str, float] | None = None
) -> list[dict[str, object]]:
    """Every war ``people_id`` fought, one record per war pairing, in order of declaration.

    A record carries the opposing people, the years it began and ended, the war's name and cause
    when the events carry them, and, once it has ended, the outcome, winner, deciding battle and
    land taken. A war still running has no ``ended``; one ended by a combatant dying out is closed
    with outcome ``"extinction"`` (a collapse that leaves the parent with no land is not seen
    here unless ``deaths`` maps people ids to when they ceased to exist, as the replayed state
    knows). Folded from the events alone (nothing stored): declared wars open a record,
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
            commander = clean_commander(payload.get("commander"))
            if commander:
                record["commander"] = commander
            taken = payload.get("regions_taken")
            record["regions_taken"] = len(taken) if isinstance(taken, list) else 0
    for (
        record
    ) in open_by_pair.values():  # (a collapse can kill a combatant with no extinction event)
        gone = {
            p: t
            for p in (people_id, record["against"])
            if (t := (deaths or {}).get(str(p))) is not None
        }
        if gone:
            who = min(gone, key=lambda p: gone[p])
            record["ended"] = gone[who]
            record["outcome"] = "extinction"
            record["ended_by"] = who
    return records


# ---- rulers -----------------------------------------------------------------------------------

# Why a ruler took charge: a people's first ruler, an heir, a usurper, or the first ruler of a
# people that broke away from another.
SUCCESSION_REASONS: tuple[str, ...] = ("founding", "heir", "usurpation", "secession")

_ONSETS = (
    "Al", "Bran", "Cael", "Dor", "Eld", "Fen", "Gar", "Hal", "Iv", "Jor", "Kar", "Lor", "Mar",
    "Nor", "Os", "Per", "Quen", "Rhy", "Sig", "Thor", "Ul", "Vor", "Wyn", "Yar", "Zan", "Ar",
    "Bel", "Cor", "Dun", "Ed", "Fal", "Gwen",
)  # fmt: skip
_MIDDLES = ("", "", "a", "e", "o", "an", "en", "ar", "or", "i")
_ENDINGS = (
    "ic", "ald", "wyn", "mund", "ric", "gar", "dis", "la", "na", "ra", "th", "mir", "ven", "sa",
    "lind", "bert",
)  # fmt: skip

# Epithets by the trait axis a ruler's character leans on (a people's temperament rubs off).
_EPITHETS: dict[str, tuple[str, ...]] = {
    "belligerence": ("the Bloody", "the Wrathful", "the Scourge"),
    "martial": ("the Conqueror", "Ironhand", "the Unbroken"),
    "ambition": ("the Bold", "the Restless", "the Builder"),
    "seafaring": ("Sea-Lord", "the Navigator", "Wavecaller"),
    "sociability": ("the Gracious", "the Peacemaker", "the Beloved"),
    "mercantilism": ("the Gilded", "the Shrewd", "the Fair-Dealer"),
    "honor": ("the Just", "the Steadfast", "Oathkeeper"),
    "cohesion": ("the Unifier", "the Wise", "the Patient"),
}


def roman(n: int) -> str:
    """``n`` (1 to 3999) as a Roman numeral; anything else as plain digits."""
    if not 0 < n < 4000:
        return str(n)
    out = ""
    for value, glyph in (
        (1000, "M"), (900, "CM"), (500, "D"), (400, "CD"), (100, "C"), (90, "XC"),
        (50, "L"), (40, "XL"), (10, "X"), (9, "IX"), (5, "V"), (4, "IV"), (1, "I"),
    ):  # fmt: skip
        while n >= value:
            out += glyph
            n -= value
    return out


def _voice(people_id: str) -> tuple[list[str], list[str], list[str]]:
    """The sounds a people's names are built from: a small, stable palette per people.

    Seeded from the id with a hash (not ``hash()``, which varies between runs), so two peoples
    sound different and each sounds like itself, in every run.
    """
    seed = int.from_bytes(hashlib.sha256(f"voice:{people_id}".encode()).digest()[:8], "big")
    rng = random.Random(seed)  # noqa: S311  (seeded name flavour, not cryptography)
    return rng.sample(_ONSETS, 4), rng.sample(_MIDDLES, 3), rng.sample(_ENDINGS, 4)


def figure_name(rng: random.Random, people_id: str, taken: dict[str, int]) -> tuple[str, int]:
    """A (name, regnal number) for a new figure of ``people_id``; ``taken`` counts names so far.

    The name sounds like the people (its palette) and, when it repeats one the people has used,
    carries the next number, as in "Doric II". ``taken`` is updated.
    """
    onsets, middles, endings = _voice(people_id)
    name = (rng.choice(onsets) + rng.choice(middles) + rng.choice(endings)).capitalize()
    number = taken.get(name, 0) + 1
    taken[name] = number
    return name, number


def epithet_for(rng: random.Random, people: People) -> str:
    """An epithet for a ruler of ``people``, leaning on the traits the people is strongest in."""
    axes = sorted(_EPITHETS)
    weights = [max(getattr(people, axis, 0.0), 0.0) ** 2 + 0.01 for axis in axes]
    return rng.choice(_EPITHETS[rng.choices(axes, weights=weights)[0]])


def figure_title(figure: Mapping[str, object]) -> str:
    """ "Doric II the Bold" from a figure payload ({name, number?, epithet?}); "" if unusable."""
    name = clean_name(figure.get("name"))
    if name is None:
        return ""
    number = figure.get("number")
    parts = [name]
    if isinstance(number, int) and not isinstance(number, bool) and number > 1:
        parts.append(roman(number))
    epithet = clean_name(figure.get("epithet"))
    if epithet:
        parts.append(epithet)
    return " ".join(parts)


def rulers_of(
    events: Sequence[Event], people_id: str, death: float | None = None
) -> list[dict[str, object]]:
    """The line of rulers of ``people_id``, oldest first, folded from ``succession`` events.

    Each record has the figure's ``id``, ``name``, ``title`` (with number and epithet), ``reason``
    it began, ``start`` and ``end`` (None while ruling). A reign ends when the next begins, or
    when the people dies out (an ``extinction`` event, or ``death``: the time the replayed state
    says it ceased to exist). Nothing is stored; events that are not well formed are skipped.
    """
    line: list[dict[str, object]] = []
    for event in events:
        if event.kind == EventKind.EXTINCTION and event.actors[:1] == (people_id,):
            if line and line[-1]["end"] is None:
                line[-1]["end"] = event.time
            continue
        if event.kind != EventKind.SUCCESSION or event.actors[:1] != (people_id,):
            continue
        figure = event.payload.get("figure")
        if not isinstance(figure, dict):
            continue
        entry = cast("Mapping[str, object]", figure)
        title = figure_title(entry)
        if not title:
            continue
        if line and line[-1]["end"] is None:
            line[-1]["end"] = event.time
        reason = event.payload.get("reason")
        line.append(
            {
                "event": event.id,
                "id": entry.get("id") if isinstance(entry.get("id"), str) else None,
                "name": clean_name(entry.get("name")),
                "title": title,
                "reason": reason if reason in SUCCESSION_REASONS else None,
                "start": event.time,
                "end": None,
            }
        )
    if death is not None and line and line[-1]["end"] is None:
        line[-1]["end"] = death  # (a collapse can end a people with no extinction event)
    return line
