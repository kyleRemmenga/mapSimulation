"""Data model: peoples, events, and project configuration.

All types are immutable, validated pydantic dataclasses (``extra="forbid"`` so typos
in hand-edited JSON are caught, and ``strict`` so ``true`` never silently becomes ``1``).
Derived data (terrain grid, regions, per-people logs) is *not* stored: it is recomputed
from the map image, the config, and the event list, so DM edits can never leave a stale
copy behind.

``Event.payload`` is a plain dict for convenience; treat it as read-only and build a
new ``Event`` (``dataclasses.replace``) to change one.
"""

import json
import math
import unicodedata
from collections.abc import Iterable
from dataclasses import replace
from enum import StrEnum
from typing import Annotated, Literal, Self

from pydantic import (
    AfterValidator,
    BeforeValidator,
    ConfigDict,
    Field,
    JsonValue,
    PlainSerializer,
    StringConstraints,
    TypeAdapter,
    ValidationError,
    model_validator,
)
from pydantic.dataclasses import dataclass

from cartulary.mapgrid import DEFAULT_MAX_DIMENSION, MAX_DIMENSION_LIMIT, Terrain
from cartulary.regions import DEFAULT_TARGET_CELLS

MAX_ACTORS = 64
MAX_PAYLOAD_CHARS = 200_000  # an event payload; real ones (a conquest's regions) are far smaller
MAX_TERRAIN_OVERRIDES = 200_000
MAX_ROAD_EDITS = 200_000
MAX_REGION_NAMES = 20_000
_STRICT_SHAPE = ConfigDict(extra="forbid", strict=True)


def _no_control(value: str) -> str:
    """Reject control/format characters (NUL, bidi overrides, ...)."""
    if any(unicodedata.category(c) in {"Cc", "Cf"} for c in value):
        msg = "control or formatting characters are not allowed"
        raise ValueError(msg)
    return value


def _no_control_except_whitespace(value: str) -> str:
    return _no_control(value.replace("\n", " ").replace("\t", " "))


def _finite_payload(payload: dict[str, JsonValue]) -> dict[str, JsonValue]:
    """Reject NaN/inf anywhere in a payload (JSON cannot represent them) and absurd sizes."""
    stack: list[JsonValue] = list(payload.values())
    while stack:
        value = stack.pop()
        if isinstance(value, float) and not math.isfinite(value):
            msg = "payload contains a non-finite number"
            raise ValueError(msg)
        if isinstance(value, list):
            stack.extend(value)
        elif isinstance(value, dict):
            stack.extend(value.values())
    if len(json.dumps(payload, separators=(",", ":"))) > MAX_PAYLOAD_CHARS:
        msg = f"payload is larger than {MAX_PAYLOAD_CHARS:,} characters"
        raise ValueError(msg)
    return payload


SLUG = r"^[a-z0-9][a-z0-9_-]{0,31}$"
PeopleId = Annotated[str, StringConstraints(pattern=SLUG)]
EventId = Annotated[str, StringConstraints(pattern=r"^[A-Za-z0-9_-]{1,40}$")]
Color = Annotated[str, StringConstraints(pattern=r"^#[0-9a-fA-F]{6}$")]
Trait = Annotated[float, Field(ge=0.0, le=1.0, allow_inf_nan=False)]
Year = Annotated[float, Field(allow_inf_nan=False, ge=-1e12, le=1e12)]
Name = Annotated[
    str,
    StringConstraints(strip_whitespace=True, min_length=1, max_length=100),
    AfterValidator(_no_control),
]
LogText = Annotated[
    str, StringConstraints(max_length=2000), AfterValidator(_no_control_except_whitespace)
]
Payload = Annotated[dict[str, JsonValue], AfterValidator(_finite_payload)]


def _terrain_in(value: object) -> object:
    if isinstance(value, str):
        try:
            return Terrain[value.upper()]
        except KeyError as exc:
            msg = f"unknown terrain {value!r}"
            raise ValueError(msg) from exc
    return value


def _terrain_out(terrain: Terrain) -> str:
    return terrain.name.lower()


# Terrain serialized by name ("forest") so hand-edited JSON stays readable.
TerrainName = Annotated[
    Terrain, BeforeValidator(_terrain_in), PlainSerializer(_terrain_out, return_type=str)
]


class EventKind(StrEnum):
    FOUNDING = "founding"
    EXPANSION = "expansion"
    WAR_DECLARED = "war_declared"
    WAR_ENDED = "war_ended"
    ALLIANCE = "alliance"
    TREATY_BROKEN = "treaty_broken"
    TRADE = "trade"
    VASSAL = (
        "vassal"  # a defeated people bows to a victor (tribute, called to its wars), or is freed
    )
    DISASTER = "disaster"
    COLLAPSE = "collapse"  # a great people shatters into successor peoples
    SPLIT = "split"  # a province breaks away (secession, or a rebel faction in a civil war)
    EXTINCTION = "extinction"
    SUCCESSION = "succession"  # a new ruler takes charge of a people (lore: decides nothing)
    CULTURE = "culture"  # a people founds, inherits, drifts into or adopts a culture
    FAITH = "faith"  # a people founds, adopts, splits from or forsakes a faith
    PLACE = "place"  # a named place is founded on the map, or falls to ruin (lore: decides nothing)
    ZONE = "zone"  # the DM paints (or lifts) a dead zone over some regions: land hard to live on
    NOTE = "note"  # free-form DM entry


# The personality axes of a People, each 0..1. Each decision is driven by one axis, so traits
# cannot cancel or contradict each other (ambition covers land expansion and tempo, honor covers
# keeping treaties and answering allies; martial also decides who looks like a good target):
#   belligerence  how readily it starts wars          martial      how well it fights them
#   ambition      land expansion and decision pace    seafaring    settling across the sea
#   sociability   forming alliances                   mercantilism opening trade routes
#   honor         keeping treaties and answering allies' calls
#   cohesion      how large a realm it can hold together before provinces break away
TRAIT_FIELDS: tuple[str, ...] = (
    "belligerence",
    "martial",
    "ambition",
    "seafaring",
    "sociability",
    "mercantilism",
    "honor",
    "cohesion",
)


@dataclass(frozen=True, config=_STRICT_SHAPE)
class People:
    """A faction/people. ``home_region`` is the region id where it starts, if the DM chose one."""

    id: PeopleId
    name: Name
    color: Color = "#888888"
    belligerence: Trait = 0.5
    martial: Trait = 0.5
    ambition: Trait = 0.5
    seafaring: Trait = 0.5
    sociability: Trait = 0.5
    mercantilism: Trait = 0.5
    honor: Trait = 0.5
    cohesion: Trait = 0.5
    # Plot armor, set by the DM (not a personality axis, so never rolled or named as a temperament):
    # 0 = none; the more, the likelier it wins wars, the lighter its war and disaster losses and the
    # likelier it settles new land. It tilts the odds and draws nothing, so 0 changes no history.
    favor: Trait = 0.0
    home_region: Annotated[int, Field(ge=0)] | None = None
    origin: Literal["dm", "generated", "split"] = "dm"


@dataclass(frozen=True, config=_STRICT_SHAPE)
class Event:
    """One entry in the world's history. ``text`` is the human-readable (editable) log line."""

    id: EventId
    time: Year
    kind: EventKind
    actors: Annotated[tuple[PeopleId, ...], Field(max_length=MAX_ACTORS)] = ()
    region: Annotated[int, Field(ge=0)] | None = None
    text: LogText = ""
    payload: Payload = Field(default_factory=dict[str, JsonValue])
    pinned: bool = False
    source: Literal["sim", "dm"] = "sim"

    @model_validator(mode="after")
    def _distinct_actors(self) -> Self:
        if len(set(self.actors)) != len(self.actors):
            msg = "actors must be distinct"
            raise ValueError(msg)
        return self


def people_payload(person: People) -> JsonValue:
    """A People as the plain JSON object stored in a split or collapse event's payload.

    ``favor`` is left out when 0, so a born people is stored exactly as it was before plot armor
    existed (the field defaults to 0 on reading).
    """
    data = _PEOPLE_ADAPTER.dump_python(person, mode="json")
    if not person.favor:
        del data["favor"]
    return data


MAX_SUCCESSORS = 6  # most peoples one collapse may create
_PEOPLE_ADAPTER = TypeAdapter(People)


def parse_child(raw: object) -> People:
    """Validate the people a ``split``/``collapse`` event creates; raises ``ValueError``.

    A child lives only inside its event's payload (the history stays a pure fold of events), so
    it must be a complete, valid ``People`` born by splitting (``origin="split"``, no homeland).
    """
    if not isinstance(raw, dict):
        msg = "a new people must be an object"
        raise ValueError(msg)
    try:
        child = _PEOPLE_ADAPTER.validate_json(json.dumps(raw))  # (JSON mode: plain objects)
    except (ValidationError, ValueError, TypeError, RecursionError) as exc:
        msg = "the new people is not valid"
        raise ValueError(msg) from exc
    if child.origin != "split" or child.home_region is not None:
        msg = "a people born by splitting must have origin 'split' and no chosen homeland"
        raise ValueError(msg)
    return child


def children_of(event: Event) -> tuple[People, ...]:
    """The peoples ``event`` brings into being, if it is shaped like a real split or collapse.

    A child counts only when its id sits in the matching actor slot (``actors[1]`` of a split,
    ``actors[i + 1]`` of a collapse), so the parent is always ``actors[0]``. Anything else is
    skipped here and rejected, with a reason, when the reducer applies the event.
    """
    if event.kind == EventKind.SPLIT:
        raws: list[object] = [event.payload.get("child")]
    elif event.kind == EventKind.COLLAPSE:
        listed = event.payload.get("children")
        if not isinstance(listed, list) or len(listed) > MAX_SUCCESSORS:
            return ()
        raws = [c.get("child") if isinstance(c, dict) else None for c in listed]
    else:
        return ()
    if len(event.actors) != len(raws) + 1:
        return ()
    found: list[People] = []
    for slot, raw in zip(event.actors[1:], raws, strict=True):
        try:
            child = parse_child(raw)
        except ValueError:
            continue
        if child.id == slot:
            found.append(child)
    return tuple(found)


def born_in(events: Iterable[Event]) -> dict[str, tuple[People, str, float]]:
    """Every people born inside the history: id -> (definition, parent id, year of birth).

    In order of birth; when two events define the same id the earlier one wins.
    """
    born: dict[str, tuple[People, str, float]] = {}
    for event in sorted(events, key=lambda e: e.time):
        for child in children_of(event):
            born.setdefault(child.id, (child, event.actors[0], event.time))
    return born


def derived_peoples(events: Iterable[Event]) -> tuple[People, ...]:
    """Every people born inside the history, in order of birth."""
    return tuple(person for person, _, _ in born_in(events).values())


@dataclass(frozen=True, config=_STRICT_SHAPE)
class TerrainOverride:
    """A DM correction to auto-detected terrain at cell ``(x, y)``."""

    x: Annotated[int, Field(ge=0)]
    y: Annotated[int, Field(ge=0)]
    terrain: TerrainName


@dataclass(frozen=True, config=_STRICT_SHAPE)
class RoadEdit:
    """A DM change to the roads at cell ``(x, y)``: lay a road cell there, or clear one."""

    x: Annotated[int, Field(ge=0)]
    y: Annotated[int, Field(ge=0)]
    road: bool


_Positive = Annotated[float, Field(gt=0.0, le=1e6, allow_inf_nan=False)]
_Fraction = Annotated[float, Field(ge=0.0, le=1.0, allow_inf_nan=False)]


@dataclass(frozen=True, config=_STRICT_SHAPE)
class SimParams:
    """DM-tunable simulation knobs.

    Defaults were calibrated on generated peoples over 1,000 years on maps of ~160 regions:
    4 peoples start about 0.3 wars per century (allies joining add ~0.15 more), 8 peoples about 1
    (+0.9), about 4 disasters are recorded per century, and 1-18% of peoples die out, more when
    the map is crowded. Crowding is the main driver: more peoples per region means more war.
    """

    people_per_cell: _Positive = 25.0  # carrying capacity per map cell of plains
    growth_rate: _Fraction = 0.03  # logistic growth per year
    action_interval: Annotated[float, Field(ge=0.25, le=1e6, allow_inf_nan=False)] = 8.0
    """Mean years between a people's decisions (not below 0.25, which bounds the work per run)."""
    founding_fraction: _Fraction = 0.5  # starting population as a share of homeland capacity
    expansion_threshold: _Fraction = 0.7  # population/capacity needed before expanding or warring
    war_chance: _Fraction = (
        0.1  # base chance per decision that a maximally belligerent people attacks
    )
    war_duration: _Positive = 6.0  # mean years a war lasts
    truce_years: _Positive = 50.0  # years before the same pair may fight again
    stalemate_chance: _Fraction = 0.15  # chance a war ends with no winner and no land change
    defender_bonus: _Positive = 1.2  # strength multiplier for the defending side
    min_viable_population: _Positive = 20.0  # below this a people dies out
    # Map cells of open water a boat can cross between coasts; 0 turns sea travel off. Only
    # neighbouring coasts are linked, so values above the widest gap you care about change little.
    sea_range: Annotated[float, Field(ge=0.0, le=1024.0, allow_inf_nan=False)] = 25.0
    sea_settlement_chance: _Fraction = 0.3  # chance a crowded people with no free land sails off
    alliance_chance: _Fraction = 0.2  # base chance per decision that a sociable people allies
    alliance_duration: _Positive = 150.0  # mean years before an alliance lapses
    betrayal_chance: _Fraction = (
        0.1  # base chance per decision that a dishonourable people breaks faith
    )
    intervention_chance: _Fraction = 0.5  # chance each ally joins a war on its friend's side
    trade_chance: _Fraction = (
        0.25  # base chance per decision that a mercantile people opens a route
    )
    trade_duration: _Positive = 100.0  # mean years before a trade route lapses
    trade_bonus: _Fraction = 0.08  # capacity gained per open route (at most 3 routes count)
    # Natural disasters per century across the whole map (0 turns them off). Ones that touch
    # nobody, or cost next to nothing, go unrecorded, so the history shows somewhat fewer.
    disaster_rate: Annotated[float, Field(ge=0.0, le=100.0, allow_inf_nan=False)] = 6.0
    cataclysm_chance: _Fraction = 0.01  # share of all disasters that are world-shaking meteors
    ruin_years: _Positive = 60.0  # years a ruined region stays unsettleable before it recovers
    # Splitting: a people holding more than ``cohesion_share * (0.5 + cohesion)`` of the map's
    # regions is overextended, and at each decision it may fracture with chance ``split_chance``
    # per unit of overextension beyond 1 (0 turns splitting off). Past ``collapse_share`` of the
    # map it may shatter into several peoples at once.
    split_chance: _Fraction = 0.08
    cohesion_share: _Fraction = 0.25  # share of the map a middling (cohesion 0.5) people can hold
    collapse_share: _Fraction = 0.5  # share of the map at which a realm may shatter
    civil_war_share: _Fraction = 0.4  # share of its regions a rebel faction takes
    max_peoples: Annotated[int, Field(ge=1, le=1000)] = 24  # no splits while this many live
    # Kinship: peoples of one culture (or of related ones) ally and trade more readily and are
    # attacked less often by each other. 0 turns it off; the effect is a modifier on existing odds,
    # never an extra random draw.
    culture_affinity: _Fraction = 0.3
    # Faith: peoples of one faith ally and trade more readily and fight each other less; peoples
    # of different faiths (bitterest between a faith and the heresy that split from it) do the
    # opposite. Like culture_affinity, a modifier on existing odds, never an extra draw; 0 = off.
    faith_effect: _Fraction = 0.3
    # Land value: fresh water (a coast), ore (mountains) and fertile plains make a region worth more
    # to settle and fight over. A modifier on existing odds (every region is worth exactly 1 at 0),
    # never an extra draw; 0 = off. Population capacity is unaffected.
    land_value: _Fraction = 0.3
    # Travel cost: a border across mountains, hills or a river is harder to cross, so peoples settle
    # past it, fight over it and trade across it less often (a weight of 1 / (1 + effect x barrier)
    # on existing odds, never an extra draw); 0 = off. Sea links are unaffected. Expansion feels it
    # twice: its chance scales with the easiest way in, then each region's weight with its own.
    barrier_effect: _Fraction = 0.5
    # Roads: a road joining two neighbouring regions (``ProjectConfig`` reads them from the picture
    # and the DM draws them) eases the barrier between them, to ``barrier x (1 - effect x road)``
    # in the weights ``barrier_effect`` makes. No road, or 0 here, leaves every weight exactly as
    # it was; no extra draw. It does not stop a cut-off province seceding (isolation reads the
    # border itself).
    road_effect: _Fraction = 0.5
    # Isolation: a people holding land cut off from its core (behind a mountain wall or river,
    # across the sea, or beyond a gap another people holds) may see that piece secede peacefully,
    # however modest its realm. A chance per decision scaled by how much of the realm is cut off;
    # 0 = off, and no draw is taken unless a piece is cut off. It reads border strength directly,
    # so it works even with barrier_effect at 0.
    isolation_effect: _Fraction = 0.15
    # Places: a standing capital, port, city or holy site makes its region carry more people, by
    # this share of the region's own capacity times the place's weight (a capital counts 1, a port
    # 0.6, a city 0.5; one place per region counts, the best). Ruined places add nothing, and
    # whoever holds the region gets the bonus. 0 = off, and the off path changes no number.
    place_effect: _Fraction = 0.2
    # Sea gaps: a wider stretch of water is harder to cross. A sea settlement or a naval war is
    # weighed by 1 / (1 + effect x gap / sea_range), the gap being the boat distance in cells, and
    # a people sails less often when its best crossing is wide. 0 = off; no extra draw.
    sea_gap_effect: _Fraction = 0.5
    # Sea bridges: extra cells of open water, beyond ``sea_range``, that boats may cross to join a
    # group of islands to the rest (only the shortest crossing between two groups is added), so no
    # island is out of reach for ever. Wide ones are weighed down by ``sea_gap_effect``. 0 = off.
    sea_bridge: Annotated[float, Field(ge=0.0, le=1024.0, allow_inf_nan=False)] = 100.0
    # Fronts: a people may fight several wars at once, but each extra front divides its strength
    # by 1 + effect (so two fronts at 0.5 cost a third of its might in both). A people already at
    # war is a tempting target for a rival and may itself open another front (up to three, allies
    # called in included). 0 = off: no strength is lost to extra wars, the engine itself never
    # starts or targets a second war for a people at war (allies may still be called in), and no
    # number changes.
    front_strain: _Fraction = 0.5
    # Vassals: a decisive victor may, instead of taking land, make the loser its vassal with chance
    # ``vassal_chance`` (0 = off: no vassals, no draw). A vassal keeps its land but pays the
    # suzerain ``tribute_share`` of its capacity, answers the suzerain's calls to war, and may
    # revolt (``revolt_chance`` per decision, raised when the suzerain is weaker or busy) or be
    # released after about ``vassal_years``.
    vassal_chance: _Fraction = 0.35
    tribute_share: _Fraction = 0.15
    revolt_chance: _Fraction = 0.15
    vassal_years: _Positive = 120.0
    # Key figures: at a coronation (an heir or a usurper) the new ruler is gifted with chance
    # ``figure_chance`` (0 = off: no figures, no draw): a conqueror, prophet, reformer or builder
    # of renown 0.5..1 who acts on the world at once (a war, a faith, a reform, a monument).
    # ``figure_effect`` (0 = off) adds a lingering boost for the reign: a conqueror's strength
    # and war odds, a builder's hold on a large realm, each scaled by 1 + effect x renown.
    figure_chance: _Fraction = 0.03
    figure_effect: _Fraction = 0.15
    # Scars: a meteor may leave a crater lake in some of the regions it ruins and a rich ore zone in
    # some it hits, recorded in the disaster's event (``payload.scars``) as a time-stamped region
    # trait; the terrain and region borders never change. ``scar_effect`` scales how often (0 = off:
    # no scars, no draw) and ``scar_lake_years`` is how long a lake lasts before the land recovers
    # (0 = for ever). Changing either later cannot invalidate saved history: every lake's end is
    # written into its event.
    scar_effect: _Fraction = 1.0
    scar_lake_years: Annotated[float, Field(ge=0.0, le=1e6, allow_inf_nan=False)] = 300.0


@dataclass(frozen=True, config=_STRICT_SHAPE)
class RegionName:
    """A DM-chosen region name, anchored to map cell ``(x, y)``.

    Anchoring to a cell (not a region id, which changes whenever the layout is recomputed)
    keeps the name with its place. If the cell stops being land the name is "orphaned": it
    is kept, reported, and not applied to any other region.
    """

    x: Annotated[int, Field(ge=0)]
    y: Annotated[int, Field(ge=0)]
    name: Name


def scaled_sea(sim: SimParams, longest_side: int) -> SimParams:
    """``sim`` with the sea range and sea bridge set for a map ``longest_side`` cells across.

    Both are absolute cells, so the 256-cell defaults (25 and 100) would leave a small map one
    landmass and a large one cut into groups no boat reaches; a tenth and two fifths of the
    longest side keep the same reach across the same share of the map.
    """
    return replace(
        sim,
        sea_range=float(max(3, round(longest_side * 0.1))),
        sea_bridge=float(max(10, round(longest_side * 0.4))),
    )


HexColor = Annotated[str, Field(pattern=r"^#[0-9a-f]{6}$")]
TERRAIN_NAMES = tuple(t.name.lower() for t in Terrain)


@dataclass(frozen=True, config=_STRICT_SHAPE)
class ProjectConfig:
    name: Name
    seed: Annotated[int, Field(ge=0, lt=2**63)] = 0
    max_dimension: Annotated[int, Field(ge=1, le=MAX_DIMENSION_LIMIT)] = DEFAULT_MAX_DIMENSION
    target_cells_per_region: Annotated[int, Field(ge=1, le=10**6)] = DEFAULT_TARGET_CELLS
    # How regions are drawn: 1 "classic" (every project made before layouts existed keeps it) or
    # 2 "natural" (borders follow ridges and rivers) or 3 (the same, but only real rivers join the
    # regions on their two banks). Changing it redraws the regions.
    layout_version: Annotated[int, Field(ge=1, le=3)] = 1
    start_year: Year = 0.0
    end_year: Year = 1000.0
    # How far one map cell is, in kilometres, for the scale bar under the map; 0 = no scale. Pure
    # display: it feeds neither the layout nor the simulation.
    km_per_cell: Annotated[float, Field(ge=0.0, le=10_000.0, allow_inf_nan=False)] = 0.0
    sim: SimParams = Field(default_factory=SimParams)
    region_names: Annotated[tuple[RegionName, ...], Field(max_length=MAX_REGION_NAMES)] = ()
    terrain_overrides: Annotated[
        tuple[TerrainOverride, ...], Field(max_length=MAX_TERRAIN_OVERRIDES)
    ] = ()
    # The colours an uploaded picture's pixels are matched to, by terrain name ("water": "#346eaa");
    # terrains left out keep the default palette. Changing it redetects the terrain.
    palette: Annotated[dict[str, HexColor], Field(max_length=len(TERRAIN_NAMES))] = Field(
        default_factory=dict[str, HexColor]
    )
    # Keep the thin water lines of an uploaded picture (rivers) when it is shrunk to
    # ``max_dimension``; otherwise the land around them outvotes them. Changing it redetects the
    # terrain. Off for every project made before it existed.
    keep_rivers: bool = False
    # Roads: pixels of an uploaded picture near this colour are read as road cells (None = do not
    # read any), and the DM's edits are laid over them in order. Roads are an overlay on the
    # terrain, not a layout input: changing them never redraws regions or trips the history guard
    # (a re-simulation is what makes the history follow them).
    road_color: HexColor | None = None
    road_edits: Annotated[tuple[RoadEdit, ...], Field(max_length=MAX_ROAD_EDITS)] = ()

    @model_validator(mode="after")
    def _palette_names(self) -> Self:
        unknown = set(self.palette) - set(TERRAIN_NAMES)
        if unknown:
            msg = f"palette terrains must be among {list(TERRAIN_NAMES)}"
            raise ValueError(msg)
        return self

    @model_validator(mode="after")
    def _years_ordered(self) -> Self:
        if self.end_year <= self.start_year:
            msg = "end_year must be greater than start_year"
            raise ValueError(msg)
        return self
