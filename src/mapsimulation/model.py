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
    model_validator,
)
from pydantic.dataclasses import dataclass

from mapsimulation.mapgrid import DEFAULT_MAX_DIMENSION, MAX_DIMENSION_LIMIT, Terrain
from mapsimulation.regions import DEFAULT_TARGET_CELLS

MAX_ACTORS = 64
MAX_PAYLOAD_CHARS = 200_000  # an event payload; real ones (a conquest's regions) are far smaller
MAX_TERRAIN_OVERRIDES = 200_000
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
    DISASTER = "disaster"
    COLLAPSE = "collapse"
    EXTINCTION = "extinction"
    NOTE = "note"  # free-form DM entry


# The personality axes of a People, each 0..1. Each decision is driven by one axis, so traits
# cannot cancel or contradict each other (ambition covers land expansion and tempo, honor covers
# keeping treaties and answering allies; martial also decides who looks like a good target):
#   belligerence  how readily it starts wars          martial      how well it fights them
#   ambition      land expansion and decision pace    seafaring    settling across the sea
#   sociability   forming alliances                   mercantilism opening trade routes
#   honor         keeping treaties and answering allies' calls
TRAIT_FIELDS: tuple[str, ...] = (
    "belligerence",
    "martial",
    "ambition",
    "seafaring",
    "sociability",
    "mercantilism",
    "honor",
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
    home_region: Annotated[int, Field(ge=0)] | None = None
    origin: Literal["dm", "generated"] = "dm"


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


@dataclass(frozen=True, config=_STRICT_SHAPE)
class TerrainOverride:
    """A DM correction to auto-detected terrain at cell ``(x, y)``."""

    x: Annotated[int, Field(ge=0)]
    y: Annotated[int, Field(ge=0)]
    terrain: TerrainName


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


@dataclass(frozen=True, config=_STRICT_SHAPE)
class ProjectConfig:
    name: Name
    seed: Annotated[int, Field(ge=0, lt=2**63)] = 0
    max_dimension: Annotated[int, Field(ge=1, le=MAX_DIMENSION_LIMIT)] = DEFAULT_MAX_DIMENSION
    target_cells_per_region: Annotated[int, Field(ge=1, le=10**6)] = DEFAULT_TARGET_CELLS
    start_year: Year = 0.0
    end_year: Year = 1000.0
    sim: SimParams = Field(default_factory=SimParams)
    region_names: Annotated[tuple[RegionName, ...], Field(max_length=MAX_REGION_NAMES)] = ()
    terrain_overrides: Annotated[
        tuple[TerrainOverride, ...], Field(max_length=MAX_TERRAIN_OVERRIDES)
    ] = ()

    @model_validator(mode="after")
    def _years_ordered(self) -> Self:
        if self.end_year <= self.start_year:
            msg = "end_year must be greater than start_year"
            raise ValueError(msg)
        return self
