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
import re
from collections.abc import Iterable, Mapping, Sequence
from itertools import islice
from typing import cast

from cartulary.model import Event, EventKind, People

# Why a war began, from most to least specific. ``ally_call``, ``secession`` and ``rebellion`` are
# never chosen by ``war_cause``: the engine sets them where an ally answers a call, rebels rise or
# a vassal rises against its suzerain.
CAUSES: tuple[str, ...] = (
    "betrayal",
    "grudge",
    "holy_war",
    "kindred",
    "sea_rivalry",
    "glory",
    "conquest",
    "border",
    "ally_call",
    "key_figure",
    "secession",
    "rebellion",
)

# Plain-text reasons (no placeholders, so they stay true after a rename), shown with a declaration.
CAUSE_PHRASES: dict[str, str] = {
    "betrayal": "to punish a broken oath",
    "grudge": "to avenge an earlier defeat",
    "holy_war": "to crush a rival creed",
    "kindred": "in a bitter quarrel among kin",
    "sea_rivalry": "to rule the waters between them",
    "glory": "in search of glory",
    "conquest": "to widen their borders",
    "border": "over a disputed border",
    "ally_call": "in answer to the call of an ally",
    "key_figure": "at the urging of a conqueror risen among them",
    "secession": "to hold the realm together",
    "rebellion": "to throw off the yoke of tribute",
}

MAX_NAME = (
    120  # longest war or battle name kept; lore is optional, so longer is dropped, not an error
)
LOOKBACK = 2000  # how many recent events ``war_cause`` reads (a grudge fades from memory)

_HERETICS = -1.0  # ``bond`` between a faith and a heresy that split from it
_CRUSADER = 0.7  # belligerence at or above this makes a people wage holy war on any other creed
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
    "holy_war": (
        "Holy War",
        "War of the Two Creeds",
        "Crusade of Ash and Banner",
        "War of the Rival Altars",
        "War of the Burning Idols",
    ),
    "kindred": (
        "War of Brothers' Blood",
        "Quarrel of Kin",
        "War of the Divided House",
        "Cousins' War",
        "War of the Sundered Hearth",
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
    "key_figure": (
        "Conqueror's War",
        "War of the Rising Banner",
        "War of the Iron Crown",
        "Great Host's War",
        "War of the Warlord's Oath",
    ),
    "secession": (
        "War of Severance",
        "Brothers' War",
        "Revolt of the Provinces",
        "War of the Broken Crown",
        "Sundering War",
    ),
    "rebellion": (
        "War of the Broken Yoke",
        "Tribute War",
        "Uprising of the Bowed",
        "War of the Cast-off Chains",
        "Vassals' Revolt",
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
    kinship: float = 0.0,
    bond: float = 0.0,
) -> str:
    """Why ``aggressor`` attacks ``defender``, from their shared past and the aggressor's nature.

    Order of precedence: a betrayal by the defender, a defeat the aggressor wants to avenge, a
    holy war (a faith against its heresy, or a belligerent people against any other creed:
    ``bond`` below 0), a quarrel among kin (``kinship`` of 1: the same culture), a sea rivalry,
    then the aggressor's temperament (belligerent: glory; ambitious: conquest), and finally a
    plain border dispute. Pure and deterministic.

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
    if bond <= _HERETICS or (bond < 0.0 and aggressor.belligerence >= _CRUSADER):
        return "holy_war"
    if kinship >= 1.0:
        return "kindred"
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


_TRUCES: tuple[str, ...] = (
    "the Long Truce", "the Grey Truce", "the Truce of Embers", "the Truce of Weary Hands",
    "the Quiet Accord", "the Winter Truce", "the Truce of the Ford", "the Hollow Truce",
)  # fmt: skip
_PEACES: tuple[str, ...] = (
    "the Peace of the Hearth", "the Peace of Salt and Iron", "the Peace of Open Gates",
    "the Hard Peace", "the Peace of the Harvest", "the Peace of Broken Spears",
)  # fmt: skip


def treaty_name(rng: random.Random, outcome: str, battle: str | None, taken: set[str]) -> str:
    """A name for the settlement that ends a war, not in ``taken`` (which it then joins).

    A stalemate ends in a truce; a decisive war in a peace named for its deciding battle when it
    had one ("the Peace of the Red Ford"), else a stock peace. A repeat gets an ordinal
    ("the Second Hard Peace"). Names are kept with their article, lower-case, like battles.
    """
    if outcome == "stalemate":
        base = rng.choice(_TRUCES)
    elif battle:
        site = battle.split(" of ", 1)[1] if " of " in battle else battle
        base = f"the Peace of {site}"
    else:
        base = rng.choice(_PEACES)
    name, count = base, 1
    while name in taken:
        count += 1
        ordinal = _ORDINALS[count - 2] if count - 2 < len(_ORDINALS) else f"{count}th"
        name = f"the {ordinal} {base.removeprefix('the ')}"
    taken.add(name)
    return name[:MAX_NAME]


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
            treaty = clean_name(payload.get("treaty"))
            if treaty:
                record["treaty"] = treaty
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

# A key figure is a gifted ruler: the gift says what they do (a conqueror makes war, a prophet
# founds or splits a faith, a reformer remakes a faith or culture, a builder raises a
# monument), and their renown (0.5..1) how much the lingering boost, when
# SimParams.figure_effect is on, is worth.
GIFTS: tuple[str, ...] = ("conqueror", "prophet", "reformer", "builder")
GIFT_NOUNS: dict[str, str] = {
    "conqueror": "a conqueror",
    "prophet": "a prophet",
    "reformer": "a reformer",
    "builder": "a builder",
}
RENOWN_RANGE = (0.5, 1.0)
_GIFT_EPITHETS: dict[str, tuple[str, ...]] = {
    "conqueror": ("the Conqueror", "the Iron-Handed", "the Warlord", "the Scourge"),
    "prophet": ("the Prophet", "the Seer", "the Voice", "the Anointed"),
    "reformer": ("the Reformer", "the Lawgiver", "the Remaker", "the Wise"),
    "builder": ("the Builder", "the Mason", "the Great", "the Founder of Cities"),
}


def gift_epithet(rng: random.Random, gift: str) -> str:
    """An epithet for a ruler with ``gift`` (lore stream)."""
    return rng.choice(_GIFT_EPITHETS[gift])


def clean_gift(gift: object, renown: object) -> tuple[str, float] | None:
    """``(gift, renown)`` from a figure payload, or None unless both are well formed."""
    if not (isinstance(gift, str) and gift in GIFTS):
        return None
    if isinstance(renown, bool) or not isinstance(renown, int | float):
        return None
    if not (RENOWN_RANGE[0] <= renown <= RENOWN_RANGE[1]):  # (also false for NaN)
        return None
    return gift, float(renown)


_ONSETS: tuple[str, ...] = (
    "Al", "Bran", "Cael", "Dor", "Eld", "Fen", "Gar", "Hal", "Iv", "Jor", "Kar", "Lor", "Mar",
    "Nor", "Os", "Per", "Quen", "Rhy", "Sig", "Thor", "Ul", "Vor", "Wyn", "Yar", "Zan", "Ar",
    "Bel", "Cor", "Dun", "Ed", "Fal", "Gwen",
)  # fmt: skip
_MIDDLES: tuple[str, ...] = ("", "", "a", "e", "o", "an", "en", "ar", "or", "i")
_ENDINGS: tuple[str, ...] = (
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


def _seeded(key: str) -> random.Random:
    """A generator seeded from ``key`` with a hash (not ``hash()``, which varies between runs)."""
    seed = int.from_bytes(hashlib.sha256(key.encode()).digest()[:8], "big")
    return random.Random(seed)  # noqa: S311  (seeded name flavour, not cryptography)


def _voice(chain: Sequence[str]) -> tuple[list[str], list[str], list[str]]:
    """The sounds names are built from: a small, stable palette per culture (or people).

    ``chain`` is a lineage, root first. The root's key gives the palette; each descendant keeps
    most of it and swaps one onset and one ending, so a culture that drifted from another still
    sounds like its kin while differing from it. Two unrelated roots sound different, and every
    run gives the same answer.
    """
    rng = _seeded(f"voice:{chain[0]}")
    onsets, middles, endings = (
        rng.sample(_ONSETS, 4),
        rng.sample(_MIDDLES, 3),
        rng.sample(_ENDINGS, 4),
    )
    for key in chain[1:]:
        step = _seeded(f"voice:{key}")
        onsets[step.randrange(len(onsets))] = step.choice(_ONSETS)
        endings[step.randrange(len(endings))] = step.choice(_ENDINGS)
    return onsets, middles, endings


def figure_name(
    rng: random.Random, voice: str | Sequence[str], taken: dict[str, int]
) -> tuple[str, int]:
    """A (name, regnal number) for a new figure; ``taken`` counts names so far.

    ``voice`` is the people's id, or its culture's lineage (root first). The name sounds like the
    culture (its palette) and, when it repeats one the people has used,
    carries the next number, as in "Doric II". ``taken`` is updated.
    """
    onsets, middles, endings = _voice([voice] if isinstance(voice, str) else voice)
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


def _deeds_by_figure(events: Sequence[Event], people_id: str) -> dict[str, list[str]]:
    """Plain-text deeds of ``people_id``'s key figures, by figure id (events tagged ``deed``)."""
    found: dict[str, list[str]] = {}
    for event in events:
        ident = event.payload.get("deed")
        if not isinstance(ident, str) or event.actors[:1] != (people_id,):
            continue
        payload = event.payload
        text: str | None = None
        if event.kind == EventKind.WAR_DECLARED:
            name = clean_name(payload.get("war_name"))
            text = f"Led the {name}" if name else "Led a war"
        elif event.kind == EventKind.FAITH:
            faith = payload.get("faith")
            name = clean_name(faith.get("name")) if isinstance(faith, dict) else None
            verb = (
                "Broke from the old faith to found"
                if payload.get("action") == "schism"
                else "Founded"
            )
            text = f"{verb} {name}" if name else "Remade the faith"
        elif event.kind == EventKind.CULTURE:
            culture = payload.get("culture")
            name = clean_name(culture.get("name")) if isinstance(culture, dict) else None
            text = f"Remade the ways of the people as the {name}" if name else "Remade the culture"
        elif event.kind == EventKind.PLACE:
            place = payload.get("place")
            name = clean_name(place.get("name")) if isinstance(place, dict) else None
            settled = isinstance(place, dict) and place.get("kind") in SETTLEMENT_KINDS
            holy = isinstance(place, dict) and place.get("kind") == "holy_site"
            verb = "Founded" if settled else ("Hallowed" if holy else "Raised")
            text = (
                f"{verb} {name}"
                if name
                else ("Founded a settlement" if settled else "Raised a monument")
            )
        if text:
            found.setdefault(ident, []).append(text)
    return found


def rulers_of(
    events: Sequence[Event], people_id: str, death: float | None = None
) -> list[dict[str, object]]:
    """The line of rulers of ``people_id``, oldest first, folded from ``succession`` events.

    Each record has the figure's ``id``, ``name``, ``title`` (with number and epithet), ``reason``
    it began, ``start`` and ``end`` (None while ruling), and for a key figure (a gifted ruler) the
    ``gift``, ``renown`` and ``deeds`` (plain texts of the events tagged with their id). A reign
    ends when the next begins, or
    when the people dies out (an ``extinction`` event, or ``death``: the time the replayed state
    says it ceased to exist). Nothing is stored; events that are not well formed are skipped.
    """
    line: list[dict[str, object]] = []
    deeds = _deeds_by_figure(events, people_id)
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
        ident = entry.get("id") if isinstance(entry.get("id"), str) else None
        gifted = clean_gift(entry.get("gift"), entry.get("renown"))
        line.append(
            {
                "event": event.id,
                "id": ident,
                "name": clean_name(entry.get("name")),
                "title": title,
                "reason": reason if reason in SUCCESSION_REASONS else None,
                "start": event.time,
                "end": None,
                "gift": gifted[0] if gifted else None,
                "renown": gifted[1] if gifted else None,
                "deeds": list(deeds.get(ident, [])) if gifted and isinstance(ident, str) else [],
            }
        )
    if death is not None and line and line[-1]["end"] is None:
        line[-1]["end"] = death  # (a collapse can end a people with no extinction event)
    return line


# ---- cultures ---------------------------------------------------------------------------------

# How a people came to its culture: founded it with itself, was born into its parent's, broke
# from the parent's into a related one, or (a DM override) was placed in one.
CULTURE_REASONS: tuple[str, ...] = ("founding", "birth", "drift", "adoption", "reform")
MAX_CUSTOMS = 8  # customs kept per culture

_CULTURE_SUFFIXES = ("ar", "ani", "ish", "ic", "ene", "ori", "an", "ite")
_DRIFT_PREFIXES = ("Nor", "Sud", "Ost", "West", "Old", "High", "Low", "Far", "Deep", "Free")
_CUSTOMS = (
    "burial in barrows", "war-songs at dawn", "oaths sworn on iron", "midwinter hearth-feasts",
    "river offerings", "tattooed lineages", "a sacred first harvest", "judgement by duel",
    "bards who rank above chiefs", "salt shared at every treaty", "sky-burial for the great",
    "a ban on eating the hunted white stag", "name-days instead of birthdays",
    "stone markers for every border", "women hold the keys of the granary",
    "the eldest speak first in council", "masks worn in battle", "a year of silence for mourners",
    "horn calls at each sunrise", "lamps floated on the water for the dead",
    "weaving as a mark of rank", "feuds settled by paying in cattle", "no roof over the throne",
    "songs carried by memory, never written",
)  # fmt: skip


def culture_name(rng: random.Random, taken: set[str]) -> str:
    """A name for a new culture ("Aldori"); unique among ``taken``, which it then joins."""
    name = ""
    for _ in range(50):
        root = (rng.choice(_ONSETS) + rng.choice(_ENDINGS)).capitalize()
        name = root + rng.choice(_CULTURE_SUFFIXES)
        if name not in taken:
            break
    else:  # (practically unreachable: thousands of combinations)
        name = f"{name} {len(taken) + 1}"
    taken.add(name)
    return name


def drift_name(rng: random.Random, parent: str, taken: set[str]) -> str:
    """A name for a culture that drifted from ``parent`` ("Noraldori"); unique among ``taken``.

    Each drift prefixes the name, so past half of ``MAX_NAME`` characters a fresh name is made
    instead (the culture still records its parent; only the name stops echoing it).
    """
    if len(parent) > MAX_NAME // 2:  # a long drift chain: start the line over with a fresh name
        return culture_name(rng, taken)
    base = parent[:1].lower() + parent[1:]
    name = ""
    for _ in range(20):
        name = rng.choice(_DRIFT_PREFIXES) + base
        if name not in taken:
            break
    else:
        name = f"{rng.choice(_DRIFT_PREFIXES)}{base} {len(taken) + 1}"
    taken.add(name)
    return name


def customs_for(rng: random.Random, inherited: Sequence[str] = ()) -> list[str]:
    """Three customs for a new culture: up to two kept from ``inherited`` (a drift), rest new."""
    kept = list(inherited)
    rng.shuffle(kept)
    chosen = kept[:2]
    pool = [c for c in _CUSTOMS if c not in chosen]
    return [*chosen, *rng.sample(pool, 3 - len(chosen))]


def culture_history(
    events: Sequence[Event], people_id: str, death: float | None = None
) -> list[dict[str, object]]:
    """The cultures ``people_id`` has belonged to, oldest first, folded from ``culture`` events.

    Each record has the culture's ``id`` and ``name`` (a culture that is only joined takes the
    name its defining event gave it), the ``reason`` the people came to it, ``start`` and ``end``
    (None while it holds; the time the next begins, or ``death``). ``parent`` is the culture it
    drifted from (an id), when it was defined here. Nothing is stored; malformed events are skipped.
    """
    names: dict[str, str] = {}
    parents: dict[str, str | None] = {}
    line: list[dict[str, object]] = []
    for event in events:
        if event.kind != EventKind.CULTURE:
            continue
        raw = event.payload.get("culture")
        if not isinstance(raw, dict):
            continue
        regional = event.region is not None  # (a province's drift: the people keeps its culture)
        culture = cast("Mapping[str, object]", raw)
        ident = culture.get("id")
        if not isinstance(ident, str):
            continue
        name = clean_name(culture.get("name"))
        if name is not None and ident not in names:
            names[ident] = name
            parent = culture.get("parent")
            parents[ident] = parent if isinstance(parent, str) else None
        if regional or event.actors[:1] != (people_id,) or ident not in names:
            continue
        if line and line[-1]["end"] is None:
            line[-1]["end"] = event.time
        reason = event.payload.get("reason")
        line.append(
            {
                "event": event.id,
                "id": ident,
                "name": names[ident],
                "parent": parents.get(ident),
                "reason": reason if reason in CULTURE_REASONS else None,
                "start": event.time,
                "end": None,
            }
        )
    if death is not None and line and line[-1]["end"] is None:
        line[-1]["end"] = death
    return line


# ---- faiths -----------------------------------------------------------------------------------

# What a faith event does: a people founds a faith, adopts a known one, breaks from its own
# faith into a new one (a schism), or gives up its faith.
FAITH_ACTIONS: tuple[str, ...] = ("found", "adopt", "schism", "forsake")
# How it came about: with the people, by birth into its parent's faith, through trade, an
# alliance or conquest, as a heresy of a rebel people, or as a ruler's reform.
FAITH_VIAS: tuple[str, ...] = (
    "founding", "birth", "trade", "alliance", "conquest", "heresy", "reform", "prophecy",
)  # fmt: skip
MAX_TENETS = 6  # tenets kept per faith

_FAITH_FORMS = (
    "the Path of {}", "the Faith of {}", "the Church of {}", "the Cult of {}", "the Way of {}",
    "the Order of {}", "the Covenant of {}", "the Rite of {}",
)  # fmt: skip
_FAITH_OBJECTS = (
    "the Silver Tide", "Hollow Flame", "the Ash Mother", "the Last Star", "Ten Thousand Stones",
    "the Weeping Oak", "the Pale Hunter", "the Twin Moons", "the Deep Well", "the First Dawn",
    "the Iron Saint", "the Wandering Sun", "the Green Silence", "the Seventh Bell",
    "the Drowned King", "the Golden Wheat", "the Black Mountain", "the Unsleeping Eye",
)  # fmt: skip
_SCHISM_PREFIXES = ("the Reformed ", "the True ", "the Old ", "the Purified ", "the Heretic ")
_TENETS = (
    "the dead are honoured with fire", "no blood may be shed in a holy place",
    "every treaty is sworn before the altar", "the first harvest belongs to the gods",
    "pilgrimage is owed once in a lifetime", "oracles are consulted before every war",
    "the hearth is sacred and may not be refused to a guest", "idols are never carved",
    "the stars are read at every birth", "the faithful may not drink while the moon is dark",
    "the strong owe service to the weak", "the sea is the road of the gods",
    "gold is the sweat of the earth and must be given back", "oaths outlive the oath-sworn",
    "the unbelieving are to be taught, not slain", "the unbelieving are to be cleansed by fire",
    "silence is the highest prayer", "song is the only true prayer",
    "the old are closer to the gods and rule the young", "fasting before every great deed",
)  # fmt: skip


def faith_name(rng: random.Random, taken: set[str]) -> str:
    """A name for a new faith ("the Path of the Silver Tide"); unique among ``taken``."""
    name = ""
    for _ in range(50):
        name = rng.choice(_FAITH_FORMS).format(rng.choice(_FAITH_OBJECTS))
        if name not in taken:
            break
    else:  # (practically unreachable: over a hundred combinations, and a name is tried 50 times)
        name = f"{name} ({len(taken) + 1})"
    taken.add(name)
    return name


def schism_name(rng: random.Random, parent: str, taken: set[str]) -> str:
    """A name for a faith that split from ``parent`` ("the Reformed Path of ..."); unique.

    Past half of ``MAX_NAME`` characters a fresh name is made instead (the faith still records
    its parent; only the name stops echoing it).
    """
    if len(parent) > MAX_NAME // 2:
        return faith_name(rng, taken)
    base = parent[4:] if parent.lower().startswith("the ") else parent
    name = ""
    for _ in range(20):
        name = rng.choice(_SCHISM_PREFIXES) + base
        if name not in taken:
            break
    else:
        name = f"{name} ({len(taken) + 1})"
    taken.add(name)
    return name


def tenets_for(rng: random.Random, inherited: Sequence[str] = ()) -> list[str]:
    """Three tenets for a new faith: up to two kept from ``inherited`` (a schism), the rest new."""
    kept = list(inherited)
    rng.shuffle(kept)
    chosen = kept[:2]
    pool = [t for t in _TENETS if t not in chosen]
    return [*chosen, *rng.sample(pool, 3 - len(chosen))]


def faith_history(
    events: Sequence[Event], people_id: str, death: float | None = None
) -> list[dict[str, object]]:
    """The faiths ``people_id`` has followed, oldest first, folded from ``faith`` events.

    Each record has the faith's ``id`` and ``name`` (a faith that is only adopted takes the name
    its defining event gave it), its ``tenets`` and ``parent`` (the faith it split from, an id,
    when defined here), how the people came to it (``action`` and ``via``), ``start`` and ``end``
    (None while followed; the time it was changed or forsaken, or ``death``). Nothing is stored;
    malformed events are skipped.
    """
    names: dict[str, str] = {}
    tenets: dict[str, list[str]] = {}
    parents: dict[str, str | None] = {}
    line: list[dict[str, object]] = []
    for event in events:
        if event.kind != EventKind.FAITH:
            continue
        action = event.payload.get("action")
        raw = event.payload.get("faith")
        found: Mapping[str, object] = (
            cast("Mapping[str, object]", raw) if isinstance(raw, dict) else {}
        )
        ident = found.get("id")
        if isinstance(ident, str) and action in ("found", "schism"):  # (only these define one)
            name = clean_name(found.get("name"))
            if name is not None and ident not in names:
                names[ident] = name
                listed = found.get("tenets")
                items = cast("list[object]", listed) if isinstance(listed, list) else []
                tenets[ident] = [t for t in (clean_name(x) for x in items) if t][:MAX_TENETS]
                parent = found.get("parent")
                parents[ident] = parent if isinstance(parent, str) else None
        if event.actors[:1] != (people_id,):
            continue
        if action == "forsake":
            if line and line[-1]["end"] is None:
                line[-1]["end"] = event.time
            continue
        if action not in FAITH_ACTIONS or not isinstance(ident, str) or ident not in names:
            continue
        if line and line[-1]["end"] is None:
            line[-1]["end"] = event.time
        via = event.payload.get("via")
        line.append(
            {
                "event": event.id,
                "id": ident,
                "name": names[ident],
                "tenets": tenets.get(ident, []),
                "parent": parents.get(ident),
                "action": action,
                "via": via if via in FAITH_VIAS else None,
                "start": event.time,
                "end": None,
            }
        )
    if death is not None and line and line[-1]["end"] is None:
        line[-1]["end"] = death
    return line


# ---- places -----------------------------------------------------------------------------------

# What a named place is. A capital is the first seat of a people; a city, port (a coastal
# region with a sea link) or fortress (mountains) is a settlement; a holy site belongs to a
# faith; a monument is raised by a ruler; a battlefield is where a war was decided.
PLACE_KINDS: tuple[str, ...] = (
    "capital", "city", "port", "fortress", "holy_site", "monument", "battlefield",
)  # fmt: skip
PLACE_ACTIONS: tuple[str, ...] = ("found", "fall")  # a place is founded, or falls to ruin
PLACE_CAUSES: tuple[str, ...] = ("war", "disaster", "abandonment")  # how a place fell
MAX_PLACES_PER_REGION = 12  # bounds how much history one region can hold

_PLACE_SUFFIXES: dict[str, tuple[str, ...]] = {
    "capital": ("hold", "burg", "gard", "heim", "stead", "ton"),
    "city": ("ford", "wick", "mere", "by", "ham", "ton", "stead", "burg"),
    "port": ("port", "haven", "mouth", "wharf", "bay"),
    "fortress": ("keep", "hold", "wall", "gate", "watch"),
}
_HOLY_WORDS = ("Sanctum", "Temple", "Minster", "Fane", "Shrine", "Kirk")  # (a second word)
_MONUMENTS = (
    "Great Hall", "Tower", "Bridge", "Statue", "Library", "Lighthouse", "Obelisk", "Gate",
    "Aqueduct", "Mausoleum", "Colossus", "Observatory",
)  # fmt: skip
SETTLEMENT_KINDS = ("capital", "city", "port", "fortress")  # places a conquest can sack


def place_name(rng: random.Random, voice: Sequence[str], kind: str, taken: set[str]) -> str:
    """A name for a new place of ``kind`` in a culture's own sounds ("Dorlaford"); unique.

    ``voice`` is the owner's culture lineage (root first, as for ruler names), so places sound
    like the people who founded them. ``taken`` holds names already used and is updated.
    """
    onsets, middles, endings = _voice(list(voice))
    suffixes = _PLACE_SUFFIXES.get(kind) or _PLACE_SUFFIXES["city"]
    name = ""
    for _ in range(50):
        root = (rng.choice(onsets) + rng.choice(middles) + rng.choice(endings)).capitalize()
        name = (
            f"{root} {rng.choice(_HOLY_WORDS)}"
            if kind == "holy_site"
            else root + rng.choice(suffixes)
        )
        if name not in taken:
            break
    else:  # (practically unreachable: hundreds of combinations per palette)
        name = f"{name} {len(taken) + 1}"
    taken.add(name)
    return name


def place_kind(event: Event) -> str | None:
    """The kind of the place a ``place`` event founds, or None if the payload has no usable one."""
    raw = event.payload.get("place")
    kind = cast("Mapping[str, object]", raw).get("kind") if isinstance(raw, dict) else None
    return kind if isinstance(kind, str) else None


def unique_name(name: str, taken: set[str]) -> str:
    """``name``, or "Second name", "Third name", ... if it is taken; the result joins ``taken``.

    Fixed pools (battles, monuments) repeat, so a repeat is told apart by an ordinal, as war
    names are. The result never exceeds ``MAX_NAME`` characters (a longer name is cut), so the
    reducer, which rejects longer names, can always accept it.
    """
    chosen, count = name[:MAX_NAME], 1
    while chosen in taken:
        count += 1
        ordinal = _ORDINALS[count - 2] if count - 2 < len(_ORDINALS) else f"{count}th"
        chosen = f"{ordinal} {name}"[:MAX_NAME]
    taken.add(chosen)
    return chosen


def monument_name(rng: random.Random, ruler: str) -> str:
    """A monument raised by ``ruler`` ("Tower of Doric II"), before it is made unique."""
    return f"{rng.choice(_MONUMENTS)} of {ruler}"


def namesake_name(rng: random.Random, ruler: str, kind: str) -> str:
    """A settlement named for ``ruler``'s given name ("Doricford"), before it is made unique."""
    words = ruler.split()
    given = words[0] if words else "Old"  # (the first word; keep inner capitals)
    given = given[:1].upper() + given[1:]
    if kind == "holy_site":  # ("Doric's Minster")
        return f"{given}'s {rng.choice(_HOLY_WORDS)}"
    suffixes = _PLACE_SUFFIXES.get(kind) or _PLACE_SUFFIXES["city"]
    return given + rng.choice(suffixes)


def battlefield_name(battle: str) -> str:
    """A battlefield's name from its battle's ("the Battle of X" -> "Battle of X")."""
    base = battle[4:] if battle.lower().startswith("the ") else battle
    return base[:1].upper() + base[1:]


def places_founded(events: Sequence[Event], people_id: str) -> list[dict[str, object]]:
    """The places ``people_id`` founded, oldest first, with whether and when each fell.

    Folded from ``place`` events (nothing stored): a record has the place's ``id``, ``name``,
    ``kind``, ``region``, the year it was ``founded`` and, if a later ``fall`` event names it,
    when it ``fell`` and why (``cause``). Events that are not well formed are skipped.
    """
    made: dict[str, dict[str, object]] = {}
    order: list[str] = []
    for event in events:
        if event.kind != EventKind.PLACE or event.region is None:
            continue
        action = event.payload.get("action")
        if action == "found":
            raw = event.payload.get("place")
            if not isinstance(raw, dict) or event.actors[:1] != (people_id,):
                continue
            found = cast("Mapping[str, object]", raw)
            ident, name, kind = found.get("id"), clean_name(found.get("name")), found.get("kind")
            if (
                not isinstance(ident, str)
                or ident in made
                or name is None
                or kind not in PLACE_KINDS
            ):
                continue
            made[ident] = {
                "event": event.id,
                "id": ident,
                "name": name,
                "kind": kind,
                "region": event.region,
                "founded": event.time,
                "fell": None,
                "cause": None,
            }
            order.append(ident)
        elif action == "fall":
            ident = event.payload.get("place_id")
            cause = event.payload.get("cause")
            if isinstance(ident, str) and ident in made and made[ident]["fell"] is None:
                made[ident]["fell"] = event.time
                made[ident]["cause"] = cause if cause in PLACE_CAUSES else None
    return [made[i] for i in order]


# ---- eras and legends -------------------------------------------------------------------------

MIN_ERA_YEARS = (
    100.0  # a great event closer than this to the last boundary is not an age of its own
)
MAX_ERAS = 12

_ERA_NAMES: dict[str, tuple[str, ...]] = {
    "meteor": ("the Age of the Falling Star", "the Age of Fire from Heaven", "the Ashen Sky"),
    "collapse": ("the Age of Shattered Crowns", "the Sundering", "the Age of Broken Thrones"),
    "extinction": ("the Age of Silence", "the Age of Empty Halls", "the Long Mourning"),
}
_ERA_LEGENDS: dict[str, tuple[str, ...]] = {
    "meteor": (
        "Old tales say the sky wept fire over {region}, and the world began again.",
        "It is told that a star fell at {region}, and nothing was the same after.",
    ),
    "collapse": (
        "Songs tell how the realm of {people} broke apart like a dropped jar.",
        "They say the crown of {people} split into many hands, and none could mend it.",
    ),
    "extinction": (
        "They say the {people} went out of the world, and their fires were never relit.",
        "Elders speak of the day the {people} were no more, and the hills kept quiet.",
    ),
    "war": (
        "Bards remember how {people} won the {war}, and the borders were redrawn.",
        "Even now the {war} is told by fires, for {people} came out of it changed.",
    ),
}


def _pick(options: tuple[str, ...], key: str) -> str:
    """One of ``options`` chosen by a hash of ``key`` (never ``hash()``: stable across runs)."""
    return options[int(hashlib.sha256(key.encode()).hexdigest(), 16) % len(options)]


def _great_event(event: Event) -> tuple[str, str, str] | None:
    """``(kind, name, legend)`` if ``event`` is great enough to open a new age, else None.

    Legends carry ``{people:id}`` / ``{region:n}`` placeholders, filled in when displayed so that
    renaming a people renames the legend. The age's own name is fixed text.
    """
    payload = event.payload
    if event.kind == EventKind.DISASTER and payload.get("type") == "meteor":
        kind = "meteor"
        where = f"{{region:{event.region}}}" if event.region is not None else "the world"
        legend = _pick(_ERA_LEGENDS[kind], event.id).replace("{region}", where)
        return kind, _pick(_ERA_NAMES[kind], event.id), legend
    if event.kind in (EventKind.COLLAPSE, EventKind.EXTINCTION) and event.actors:
        kind = "collapse" if event.kind == EventKind.COLLAPSE else "extinction"
        legend = _pick(_ERA_LEGENDS[kind], event.id).replace(
            "{people}", f"{{people:{event.actors[0]}}}"
        )
        return kind, _pick(_ERA_NAMES[kind], event.id), legend
    if event.kind == EventKind.WAR_ENDED and event.actors:
        taken = payload.get("regions_taken")
        name = clean_name(payload.get("war_name"))
        winner = payload.get("winner")
        if name and isinstance(winner, str) and isinstance(taken, list) and len(taken) >= 3:
            legend = (
                _pick(_ERA_LEGENDS["war"], event.id)
                .replace("{people}", f"{{people:{winner}}}")
                .replace("{war}", name)
            )
            return "war", f"the Age after {the(name)}", legend
    return None


def eras_of(events: Sequence[Event], start: float, end: float) -> list[dict[str, object]]:
    """The named ages of a history, folded from its events (nothing stored).

    The history opens in "the Dawn Age"; each great event (a meteor, a realm's collapse, a people
    dying out, a war that took three regions or more) that falls at least ``MIN_ERA_YEARS`` after
    the last boundary opens a new age named for it, with a legend. A repeated name gets an
    ordinal. At most ``MAX_ERAS`` ages, so a long history keeps only its earliest great events.
    Records: ``name``, ``start``, ``end``, ``kind``, ``legend`` (None for the dawn), ``event``.
    """
    ages: list[dict[str, object]] = [
        {"name": "the Dawn Age", "start": start, "end": end, "kind": "dawn", "legend": None,
         "event": None}
    ]  # fmt: skip
    used = {"the Dawn Age"}
    for event in sorted(events, key=lambda e: e.time):
        if len(ages) >= MAX_ERAS or event.time > end:
            break
        great = _great_event(event)
        if great is None:
            continue
        last = ages[-1]
        began = last["start"]
        if not isinstance(began, int | float) or event.time - began < MIN_ERA_YEARS:
            continue
        kind, name, legend = great
        count = 1
        base = name
        while name in used:
            count += 1
            ordinal = _ORDINALS[count - 2] if count - 2 < len(_ORDINALS) else f"{count}th"
            name = f"the {ordinal} {base.removeprefix('the ')}"
        used.add(name)
        last["end"] = event.time
        ages.append(
            {"name": name[:MAX_NAME], "start": event.time, "end": end, "kind": kind,
             "legend": legend, "event": event.id}
        )  # fmt: skip
    return ages


# ---- epithets and myths -----------------------------------------------------------------------

_PEOPLE_EPITHETS: dict[str, tuple[str, ...]] = {
    "vanished": ("the Vanished", "the Lost", "the Last Remembered"),
    "unbroken": ("the Unbroken", "the Undefeated", "the Unyielding"),
    "victorious": ("the Victorious", "the Triumphant", "the Iron-Handed"),
    "conquering": ("the Conquerors", "the Land-Takers", "the Wide-Reaching"),
    "embattled": ("the Embattled", "the Besieged", "the Scarred"),
    "seafaring": ("the Seafarers", "the Wave-Riders", "the Far-Sailing"),
    "sworn": ("the Oathkeepers", "the Well-Allied", "the Friends of Many"),
}
_MYTH_FORMS: tuple[str, ...] = (
    "It is told that {commander}, who led {people} at {battle}, was never seen to flinch.",
    "At {battle}, {commander} of {people} turned the {war} with a single stand; the hills "
    "remember.",
    "{people} sing of {commander} and {battle}, and of how the {war} was won.",
)


def epithet_of(
    events: Sequence[Event], people_id: str, death: float | None = None
) -> dict[str, str] | None:
    """An epithet earned by a people's history, or None if it has earned none yet.

    Derived from its wars, voyages and treaties (nothing stored), in this order of precedence:
    gone from the world; undefeated after three wins; victorious; conquerors of six regions or
    more; embattled (three defeats and no win); seafarers (three voyages); oathkeepers (four
    alliances). Returns ``{"epithet": ..., "because": ...}``; the wording is picked by a hash of
    the people's id, so it never changes between runs.
    """
    wars = [w for w in wars_of(events, people_id, {people_id: death} if death is not None else None)
            if w.get("outcome") in ("attacker_victory", "defender_victory")]  # fmt: skip
    won = [w for w in wars if w.get("winner") == people_id]
    lost = [w for w in wars if w.get("winner") not in (None, people_id)]
    taken = sum(int(str(w.get("regions_taken") or 0)) for w in won)
    voyages = sum(
        1
        for e in events
        if e.kind == EventKind.EXPANSION
        and e.actors[:1] == (people_id,)
        and e.payload.get("by_sea")
    )
    alliances = sum(1 for e in events if e.kind == EventKind.ALLIANCE and people_id in e.actors)
    died = death is not None or any(
        e.kind == EventKind.EXTINCTION and e.actors[:1] == (people_id,) for e in events
    )
    if died:
        kind, why = "vanished", "it passed out of history"
    elif len(won) >= 3 and not lost:
        kind, why = "unbroken", f"won {len(won)} wars and lost none"
    elif len(won) >= 3:
        kind, why = "victorious", f"won {len(won)} wars"
    elif taken >= 6:
        kind, why = "conquering", f"took {taken} regions in war"
    elif len(lost) >= 3 and not won:
        kind, why = "embattled", f"lost {len(lost)} wars without a victory"
    elif voyages >= 3:
        kind, why = "seafaring", f"settled {voyages} shores by sea"
    elif alliances >= 4:
        kind, why = "sworn", f"swore {alliances} alliances"
    else:
        return None
    return {"epithet": _pick(_PEOPLE_EPITHETS[kind], people_id), "because": why}


def myths_of(
    events: Sequence[Event], people_id: str, death: float | None = None, limit: int = 3
) -> list[dict[str, object]]:
    """Tales grown from the people's greatest victories (derived; nothing stored).

    One for each of the (up to ``limit``) wars it won that took the most land and had a named
    commander, a battle and a war name. Records: ``war`` (name), ``year`` it ended and ``text``,
    which carries a ``{people:<id>}`` placeholder to be worded in today's name.
    """
    deaths = {people_id: death} if death is not None else None
    candidates: list[tuple[int, float, dict[str, object]]] = []
    for war in wars_of(events, people_id, deaths):
        commander = war.get("commander")
        battle = war.get("battle")
        name = war.get("name")
        ended = war.get("ended")
        if (
            war.get("winner") != people_id
            or not isinstance(commander, dict)
            or not isinstance(battle, dict)
            or not isinstance(name, str)
            or not isinstance(ended, int | float)
        ):
            continue
        taken = int(str(war.get("regions_taken") or 0))
        leader = cast("Mapping[str, object]", commander)
        fight = cast("Mapping[str, object]", battle)
        fills = {
            "commander": str(leader.get("name", "its commander")),
            "people": f"{{people:{people_id}}}",
            "battle": str(fight.get("name", "the field")),
            "war": name,
        }
        # (one pass, so a name that happens to contain "{war}" is never substituted again)
        text = re.sub(
            r"\{(commander|people|battle|war)\}",
            lambda m, fills=fills: fills[m.group(1)],
            _pick(_MYTH_FORMS, f"{people_id}:{name}"),
        )
        candidates.append((taken, float(ended), {"war": name, "year": float(ended), "text": text}))
    candidates.sort(key=lambda c: (-c[0], c[1]))
    return [c[2] for c in candidates[:limit]]
