"""Event-sourced world state.

``WorldState`` is *derived* data: it is exactly the fold of ``apply`` over a list of
events (in chronological order). The engine decides what happens and then calls the same
``apply``, so a DM-edited event list always means something precise: replay it and the
state follows. ``apply`` uses no randomness; every event carries what it needs in its
``actors``, ``region`` and ``payload``:

========== ============================================================================
kind       fields used
========== ============================================================================
founding   actors=(people,), region=homeland, payload.population
expansion  actors=(people,), region=newly claimed region; optional payload.by_sea (bool)
           and payload.from_region (the owned region the boats left from)
war_declared  actors=(aggressor, defender)
alliance   actors=(a, b), both alive, not at war, not already allied
treaty_broken  actors=(a, b), must be allied; payload.reason (optional text)
trade      actors=(a, b), payload.action "open" (both alive, not at war, not already trading)
           or "close" (must be open); optional payload.reason. Each open route adds
           ``trade_bonus`` to both peoples' capacity (at most TRADE_ROUTE_CAP routes count).
disaster   actors=(affected peoples, all alive; may be empty), region=epicentre, payload:
           type (one of DISASTER_TYPES), severity [0, 1], regions [region ids hit; may be empty
           for a plague], casualties {people: fraction in [0, 1)} (keys must be actors),
           lost_regions [regions ruined: released by their owner, who must be an actor],
           optional ruins {region: year} [every region ruined, owned or not, mapped to the year
           it recovers; until then nobody may found or settle it. Recorded in the event, so
           changing ``SimParams.ruin_years`` later cannot invalidate history; events without
           ``ruins`` leave no scar and lost regions are free at once]. Optional scars {region:
           {kind, from, until, strength}} [a time-stamped trait of a region hit, never a terrain
           change: kind one of SCAR_KINDS, from <= the event's time, until a later year or null for
           ever, strength 0..1; see ``scar_at``, ``scar_capacity``]. Peoples left too small die
           out via a separate extinction event.
war_declared (also) rejected between trading peoples: close the route first;
           rejected between allies: the treaty must be broken first;
           optional payload.intervention (bool) / payload.on_behalf_of (people id); these
           two are informational labels and are not checked against the alliances
war_ended  actors=(aggressor, defender), payload: outcome ("attacker_victory",
           "defender_victory", "stalemate"), winner/loser (people ids, null on
           stalemate), regions_taken [region ids], casualties {people: fraction}
extinction actors=(people,); its remaining regions become unowned
split      actors=(parent, child), payload: child (a full People, origin "split"; its id must be
           the second actor), cause ("secession", "civil_war" or "isolation"), regions [parent's
           regions that pass to the child; the parent keeps at least one], population_share (0, 1)
           of the parent's current population that goes with them. A civil war also opens a war with
           the child as aggressor, which ends through the usual war_ended event.
collapse   actors=(parent, child, child, ...) (two or more children), payload.children: a list
           (same order as the actors) of {child (a People), regions, population_share}; regions
           are disjoint and the shares sum to at most 1. What the children do not take stays
           with the parent; a parent left with no regions dies out (like an extinction).
culture    actors=(people,), alive; payload.culture {id, name, parent?, customs?} and payload.reason
           (one of lore.CULTURE_REASONS). An id the history has not seen defines the culture (name
           needed; parent, if any, must be known); a known id just joins it. Sets the people's
           culture, which only feeds ``kinship`` (a modifier on alliance, trade and war-target
           odds); an extinction clears it. With ``event.region`` set it is a *regional* drift
           instead: payload.regions (a list holding event.region, all held by the actor) grow into
           the culture within the realm, the people's own culture unchanged; it is lore only
           (``regional_culture_of``: it stands while the people holds the region, and revives if it
           retakes it; nothing
           in the rules reads it).
faith      actors=(people,), alive; payload.action (one of lore.FAITH_ACTIONS) and payload.via (one
           of lore.FAITH_VIAS). "found" defines a new faith (payload.faith {id, name, tenets?}; the
           id must be new) and the people follows it; "schism" does the same for a faith that splits
           from a known one (payload.faith.parent); "adopt" has the people follow a known faith
           (payload.faith {id}); "forsake" ends its faith (it must have one). Feeds only ``bond`` (a
           modifier on alliance, trade and war-target odds); an extinction clears it.
place      event.region (a region on the map) and payload.action (one of lore.PLACE_ACTIONS).
           "found": actors=(people,), alive; payload.place {id, name, kind} (kind one of
           lore.PLACE_KINDS, the id new; at most MAX_PLACES_PER_REGION places per region).
           "fall": actors=() or (people,); payload.place_id a place still standing in that same
           region and payload.cause (one of lore.PLACE_CAUSES); it becomes a ruin. Places are
           lore, except that a standing one raises its region's capacity by SimParams.place_effect
           (``place_boost``). Who holds one is whoever owns its region now.
zone       actors=() and payload.action "paint" or "clear"; payload.regions (distinct region ids on
           the map, at most MAX_ZONE_REGIONS); event.region, if set, is one of them. "paint" lays a
           ``dead`` scar from the event's time over every region: payload.strength (0, 1], optional
           payload.until (a later year; null or absent = for ever) and payload.label (text). It
           replaces whatever scar stood there. "clear" ends the dead scars standing on those
           regions at the event's time (at least one must stand); other scars are left alone. The
           DM's order, never the engine's: it acts whatever ``scar_effect`` is, draws nothing, and
           its holders' growth is committed first.
succession actors=(people,), alive; payload.figure {id, name, number?, epithet?, gift?, renown?}
           (the new ruler; a gift, one of lore.GIFTS, makes them a key figure and needs a renown
           of 0.5..1) and payload.reason (one of lore.SUCCESSION_REASONS). Replaces the people's
           ruler. Only a gift and renown reach the rules (``SimParams.figure_effect``); the rest is
           lore. An extinction clears it.
vassal     actors=(suzerain, vassal), payload.action "submit" (both alive, not at war or allied; the
           vassal has no suzerain and no vassals, the suzerain is no vassal and has fewer than
           MAX_VASSALS) or "release" (the vassal must serve that suzerain); optional payload.reason
           and payload.war_name (text). A vassal pays the suzerain ``SimParams.tribute_share``
           of its capacity (see ``capacity_of``); war and alliance between the pair are rejected
           until released. An extinction or collapse of either ends the tie without an event.
note       ignored
========== ============================================================================

Lore (never read by the rules, always optional): ``payload.war_name`` / ``cause`` on war_declared
and on a civil-war split name the war and say why it began (kept as ``War.name``); war_ended may
repeat ``war_name`` and carry ``battle`` {name, region}. See ``cartulary.lore``.

Other kinds raise ``InvalidEventError`` until the simulation supports them. A child people
exists only in its event's payload: the state keeps its definition in ``extra_peoples``.
Coordinates and regions come from ``cartulary.regions``.
"""

import math
import re
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field, replace

from pydantic import JsonValue

from cartulary.lore import (
    CULTURE_REASONS,
    FAITH_ACTIONS,
    FAITH_VIAS,
    GIFTS,
    MAX_CUSTOMS,
    MAX_PLACES_PER_REGION,
    MAX_TENETS,
    PLACE_ACTIONS,
    PLACE_CAUSES,
    PLACE_KINDS,
    SUCCESSION_REASONS,
    clean_gift,
    clean_name,
)
from cartulary.mapgrid import Terrain
from cartulary.model import MAX_SUCCESSORS, Event, EventKind, People, SimParams, parse_child
from cartulary.regions import Region, RegionGraph
from cartulary.sea import links_from_gaps

# How much each resource adds to a region's value at ``land_value`` 1 (see ``region_value``).
_WATER_RICHNESS = 0.5
_ORE_RICHNESS = 1.0
_GRAIN_RICHNESS = 0.5

# People supported per map cell, relative to plains.
TERRAIN_DENSITY: dict[Terrain, float] = {
    Terrain.WATER: 0.0,
    Terrain.PLAINS: 1.0,
    Terrain.FOREST: 0.6,
    Terrain.DESERT: 0.15,
    Terrain.MOUNTAIN: 0.2,
    Terrain.SNOW: 0.05,
}

Snapshot = tuple[object, ...]

_REGION_KEY = re.compile(r"0|[1-9][0-9]{0,8}")  # a region number as a JSON object key
MIN_FOUNDING_POPULATION = 1.0
# How much each kind of standing place adds to its region's capacity (times SimParams.place_effect).
PLACE_WEIGHT: dict[str, float] = {
    "capital": 1.0,
    "port": 0.6,
    "city": 0.5,
    "holy_site": 0.25,
    "monument": 0.2,
    "fortress": 0.1,
    "battlefield": 0.0,
}
TRADE_ROUTE_CAP = 3  # routes beyond this add no further capacity (and the engine opens none)
# Scars: a region's time-stamped trait laid over its terrain (the map, regions and layout never
# change). A lake (water: little or no capacity, unsettleable, a barrier), rich ground (a mining
# bonanza: more capacity and value), a mountain (hook: harder to live on and to cross) or a dead
# zone (hard to live on, a barrier; laid only by the DM's ``zone`` event). Recorded in a disaster's
# or zone's payload so changing ``SimParams`` later cannot invalidate history; sea links ignore
# them.
SCAR_KINDS = ("lake", "rich", "mountain", "dead")
SCAR_BLOCKS_SETTLEMENT = 0.9  # a lake or dead zone this strong cannot be founded in or settled
SCAR_RICH_CAPACITY = 0.75  # capacity gained per unit of a rich zone's strength
SCAR_MOUNTAIN_LOSS = 0.5  # capacity lost per unit of a mountain scar's strength
SCAR_DEAD_LOSS = 0.95  # capacity lost per unit of a dead zone's strength (5% always remains)
MAX_ZONE_REGIONS = 5000  # most regions one ``zone`` event may name
ZONE_ACTIONS = ("paint", "clear")
SCAR_RICH_VALUE = 1.0  # value gained per unit of a rich zone's strength (times ``land_value``)
MAX_VASSALS = 3  # vassals one suzerain holds (the engine takes no more; the reducer refuses more)
MAX_POPULATION = 1e12
DISASTER_TYPES = (
    "flood", "earthquake", "volcano", "wildfire", "drought", "blizzard", "plague", "meteor",
)  # fmt: skip
_FIGURE_ID = re.compile(r"[A-Za-z0-9_-]{1,40}")
OUTCOMES = ("attacker_victory", "defender_victory", "stalemate")
SPLIT_CAUSES = ("secession", "civil_war", "isolation")
MAX_TOTAL_PEOPLES = 1_000  # peoples one history may hold (the DM's plus those born in it)


class InvalidEventError(ValueError):
    """An event cannot be applied to the current state."""


def pair_key(a: str, b: str) -> frozenset[str]:
    return frozenset((a, b))


def region_value(region: Region, land_value: float) -> float:
    """1 + ``land_value`` x richness: a coast (water), mountains (ore) and plains (grain).

    Exactly 1.0 when ``land_value`` is 0, so the effect can be switched off without a trace.
    """
    if land_value <= 0.0 or region.cell_count == 0:
        return 1.0
    ore = (region.count(Terrain.MOUNTAIN) + region.count(Terrain.SNOW)) / region.cell_count
    grain = region.count(Terrain.PLAINS) / region.cell_count
    water = 1.0 if region.coastal else 0.0
    return 1.0 + land_value * (
        _WATER_RICHNESS * water + _ORE_RICHNESS * ore + _GRAIN_RICHNESS * grain
    )


@dataclass(frozen=True)
class SimContext:
    """Immutable inputs shared by every state/engine instance of one simulation."""

    regions: RegionGraph
    peoples: dict[str, People]
    params: SimParams
    capacity: tuple[float, ...] = field(init=False)
    sea: tuple[frozenset[int], ...] = field(init=False)  # boat-reachable regions per region
    reach: tuple[frozenset[int], ...] = field(init=False)  # land neighbours plus sea links
    sea_gap: dict[tuple[int, int], int] = field(init=False)  # boat distance per linked (low, high)
    value: tuple[float, ...] = field(init=False)  # how much each region is worth wanting (>= 1)

    def __post_init__(self) -> None:
        caps = tuple(
            self.params.people_per_cell
            * sum(n * TERRAIN_DENSITY[Terrain(t)] for t, n in enumerate(r.terrain_counts))
            for r in self.regions.regions
        )
        object.__setattr__(self, "capacity", caps)
        object.__setattr__(
            self,
            "value",
            tuple(region_value(r, self.params.land_value) for r in self.regions.regions),
        )
        gaps = self.regions.sea_gaps(self.params.sea_range, self.params.sea_bridge)
        object.__setattr__(self, "sea_gap", gaps)
        sea = links_from_gaps(len(self.regions.regions), gaps)
        object.__setattr__(self, "sea", sea)
        reach = tuple(n | s for n, s in zip(self.regions.neighbors, sea, strict=True))
        object.__setattr__(self, "reach", reach)


@dataclass(frozen=True)
class Scar:
    """A standing trait of one region: ``kind`` from year ``since`` until ``until`` (None = for
    ever), of ``strength`` 0..1. Derived from a disaster's ``payload.scars``."""

    kind: str
    since: float
    until: float | None
    strength: float

    def stands(self, time: float) -> bool:
        return self.since <= time and (self.until is None or self.until > time)

    def capacity_factor(self) -> float:
        """What this scar does to the region's capacity (exactly 1.0 for none)."""
        if self.kind == "lake":
            return 1.0 - self.strength
        if self.kind == "rich":
            return 1.0 + SCAR_RICH_CAPACITY * self.strength
        if self.kind == "mountain":
            return 1.0 - SCAR_MOUNTAIN_LOSS * self.strength
        return 1.0 - SCAR_DEAD_LOSS * self.strength

    def barrier(self) -> float:
        """How hard a border into this region is made (0 for rich ground)."""
        return 0.0 if self.kind == "rich" else self.strength


@dataclass
class PeopleState:
    alive: bool
    population: float  # as of ``as_of``; use ``WorldState.population_at`` for other times
    as_of: float


@dataclass(frozen=True)
class War:
    aggressor: str
    defender: str
    started: float
    name: str | None = None  # lore carried by the declaring event; never affects the rules


@dataclass(frozen=True)
class Ruler:
    """A people's current ruler, as its last ``succession`` event named them."""

    id: str
    name: str
    number: int
    epithet: str | None
    since: float
    gift: str | None = None  # a key figure's gift (lore.GIFTS); None for an ordinary ruler
    renown: float = 0.0  # a key figure's renown (0.5..1); 0 for an ordinary ruler


@dataclass(frozen=True)
class Culture:
    """A culture the history has defined: lore plus its place in a family of related cultures."""

    id: str
    name: str
    parent: str | None  # the culture it drifted from, if any
    customs: tuple[str, ...]


@dataclass(frozen=True)
class Faith:
    """A faith the history has defined: lore plus the faith it split from, if any."""

    id: str
    name: str
    parent: str | None  # the faith it split from (a schism), if any
    tenets: tuple[str, ...]


@dataclass(frozen=True)
class Place:
    """A named place the history has founded; ``fell`` is when it was ruined, if it was."""

    id: str
    name: str
    kind: str
    region: int
    founder: str
    founded: float
    fell: float | None = None
    fell_cause: str | None = None


class WorldState:
    def __init__(self, ctx: SimContext, start: float) -> None:
        self.ctx = ctx
        self.now = start
        self.owner: list[str | None] = [None] * len(ctx.regions.regions)
        self.regions_of: dict[str, set[int]] = {}
        self.peoples: dict[str, PeopleState] = {}
        self.wars: dict[frozenset[str], War] = {}
        self.last_war_end: dict[frozenset[str], float] = {}
        self.alliances: dict[frozenset[str], float] = {}  # pair -> when sworn
        self.trade: dict[frozenset[str], float] = {}  # pair -> when the route opened
        self.vassals: dict[str, tuple[str, float]] = {}  # vassal -> (its suzerain, when it bowed)
        self.last_treaty_end: dict[frozenset[str], float] = {}
        self.ruined_until: dict[int, float] = {}  # region -> year it recovers from a disaster
        self.scars: dict[int, Scar] = {}  # region -> its latest scar (see ``scar_at``)
        self.extra_peoples: dict[str, People] = {}  # peoples born in the history (splits)
        self.rulers: dict[str, Ruler] = {}  # living peoples' current rulers (lore only)
        self.cultures: dict[str, Culture] = {}  # every culture the history has defined
        self.culture_of: dict[str, str] = {}  # living peoples' cultures
        # region -> (regional culture id, the people it drifted within); stands only while that
        # people still holds the region (see ``regional_culture_of``)
        self.regional_cultures: dict[int, tuple[str, str]] = {}
        self.faiths: dict[str, Faith] = {}  # every faith the history has defined
        self.faith_of: dict[str, str] = {}  # living peoples' faiths (a people may have none)
        self.places: dict[str, Place] = {}  # every named place founded (ruined ones too)
        self.place_boost: dict[int, float] = {}  # region -> weight of its best standing place

    # ---- queries -----------------------------------------------------------------------

    def knows(self, people_id: str) -> bool:
        """Is this a people of the project, or one born in the history so far?"""
        return people_id in self.ctx.peoples or people_id in self.extra_peoples

    def person(self, people_id: str) -> People:
        """The definition of a people, whether set up by the DM or born in the history."""
        born = self.extra_peoples.get(people_id)
        return born if born is not None else self.ctx.peoples[people_id]

    def is_alive(self, people_id: str) -> bool:
        state = self.peoples.get(people_id)
        return state is not None and state.alive

    def living(self) -> list[str]:
        return sorted(pid for pid, s in self.peoples.items() if s.alive)

    def is_ruined(self, region: int, time: float) -> bool:
        """Is ``region`` still in ruins at ``time`` (so nobody may settle it)?"""
        return self.ruined_until.get(region, -math.inf) > time

    def scar_at(self, region: int, time: float) -> Scar | None:
        """The scar standing on ``region`` at ``time`` (entries expire lazily), if any."""
        scar = self.scars.get(region)
        return scar if scar is not None and scar.stands(time) else None

    def scar_blocks(self, region: int, time: float) -> bool:
        """Is ``region`` a lake or dead zone nobody may found or settle at ``time``?"""
        scar = self.scar_at(region, time)
        return (
            scar is not None
            and scar.kind in ("lake", "dead")
            and scar.strength >= SCAR_BLOCKS_SETTLEMENT
        )

    def scar_barrier(self, region: int, time: float) -> float:
        """How much a standing scar hardens the borders of ``region`` (0 for none)."""
        scar = self.scar_at(region, time)
        return 0.0 if scar is None else scar.barrier()

    def trade_partners(self, people_id: str) -> list[str]:
        return sorted(next(iter(k - {people_id})) for k in self.trade if people_id in k)

    def region_capacity(self, region: int) -> float:
        """What ``region`` supports now: its land capacity, more where a good place stands, and
        changed by a standing scar (a lake supports next to nothing, rich ground more)."""
        boost = self.place_boost.get(region, 0.0)
        capacity = self.ctx.capacity[region] * (1.0 + self.ctx.params.place_effect * boost)
        if self.scars:  # (read as of the last event, so growth between events is continuous)
            scar = self.scar_at(region, self.now)
            if scar is not None:
                capacity *= scar.capacity_factor()
        return capacity

    def _own_capacity(self, people_id: str) -> float:
        """Land capacity (more where a place stands), plus ``trade_bonus`` per open trade route."""
        land = sum(self.region_capacity(r) for r in self.regions_of.get(people_id, ()))
        routes = min(len(self.trade_partners(people_id)), TRADE_ROUTE_CAP)
        return land * (1.0 + self.ctx.params.trade_bonus * routes)

    def capacity_of(self, people_id: str) -> float:
        """What a people's land supports: its own capacity, less the tribute a vassal pays its
        suzerain and plus the tribute a suzerain receives from each vassal."""
        capacity = self._own_capacity(people_id)
        if not self.vassals:  # (the common case, and exactly the old number)
            return capacity
        share = self.ctx.params.tribute_share
        if people_id in self.vassals:
            capacity *= 1.0 - share
        for vassal in self.vassals_of(people_id):
            capacity += share * self._own_capacity(vassal)
        return capacity

    def vassals_of(self, people_id: str) -> list[str]:
        return sorted(v for v, (suzerain, _) in self.vassals.items() if suzerain == people_id)

    def suzerain_of(self, people_id: str) -> str | None:
        entry = self.vassals.get(people_id)
        return None if entry is None else entry[0]

    def population_at(self, people_id: str, time: float) -> float:
        """Logistic growth from the last committed population toward current capacity."""
        state = self.peoples.get(people_id)
        if state is None or not state.alive:
            return 0.0
        capacity = self.capacity_of(people_id)
        if capacity <= 0 or state.population <= 0:
            return 0.0
        dt = max(0.0, time - state.as_of)
        # Logistic curve in a form whose denominator is always positive, even when the
        # population is astronomically above capacity: n*C / (n + (C-n)*e^(-r*dt)).
        n = state.population
        decay = math.exp(-self.ctx.params.growth_rate * dt)
        return n * capacity / (n * (1.0 - decay) + capacity * decay)

    def allies_of(self, people_id: str) -> list[str]:
        return sorted(next(iter(k - {people_id})) for k in self.alliances if people_id in k)

    def at_war(self, people_id: str) -> bool:
        return any(people_id in key for key in self.wars)

    def snapshot(self) -> Snapshot:
        """Comparable summary of the whole state (tests use it to check replay == live)."""
        return (
            self.now,
            tuple(self.owner),
            tuple(sorted((p, s.alive, s.population, s.as_of) for p, s in self.peoples.items())),
            tuple(sorted((tuple(sorted(k)), w.aggressor, w.started) for k, w in self.wars.items())),
            tuple(sorted((tuple(sorted(k)), t) for k, t in self.last_war_end.items())),
            tuple(sorted((tuple(sorted(k)), t) for k, t in self.alliances.items())),
            tuple(sorted((tuple(sorted(k)), t) for k, t in self.trade.items())),
            tuple(sorted(self.vassals.items())),
            tuple(sorted((tuple(sorted(k)), t) for k, t in self.last_treaty_end.items())),
            tuple(sorted(self.ruined_until.items())),
            tuple(sorted(self.scars.items())),
            tuple(sorted(self.extra_peoples.items(), key=lambda item: item[0])),
            tuple(sorted(self.rulers.items())),
            tuple(sorted(self.cultures.items())),
            tuple(sorted(self.culture_of.items())),
            tuple(sorted(self.regional_cultures.items())),
            tuple(sorted(self.faiths.items())),
            tuple(sorted(self.faith_of.items())),
            tuple(sorted(self.places.items())),
        )

    def copy(self) -> "WorldState":
        """Independent copy (shares only the immutable context)."""
        clone = WorldState(self.ctx, self.now)
        clone.owner = list(self.owner)
        clone.regions_of = {p: set(r) for p, r in self.regions_of.items()}
        clone.peoples = {
            p: PeopleState(s.alive, s.population, s.as_of) for p, s in self.peoples.items()
        }
        clone.wars = dict(self.wars)
        clone.last_war_end = dict(self.last_war_end)
        clone.alliances = dict(self.alliances)
        clone.trade = dict(self.trade)
        clone.vassals = dict(self.vassals)
        clone.last_treaty_end = dict(self.last_treaty_end)
        clone.ruined_until = dict(self.ruined_until)
        clone.scars = dict(self.scars)
        clone.extra_peoples = dict(self.extra_peoples)
        clone.rulers = dict(self.rulers)
        clone.cultures = dict(self.cultures)
        clone.culture_of = dict(self.culture_of)
        clone.regional_cultures = dict(self.regional_cultures)
        clone.faiths = dict(self.faiths)
        clone.faith_of = dict(self.faith_of)
        clone.places = dict(self.places)
        clone.place_boost = dict(self.place_boost)
        return clone

    # ---- reducer -----------------------------------------------------------------------

    def apply(self, event: Event) -> None:
        if event.time < self.now:
            msg = f"event {event.id} at {event.time} is earlier than current time {self.now}"
            raise InvalidEventError(msg)
        handler = {
            EventKind.FOUNDING: self._founding,
            EventKind.EXPANSION: self._expansion,
            EventKind.WAR_DECLARED: self._war_declared,
            EventKind.WAR_ENDED: self._war_ended,
            EventKind.ALLIANCE: self._alliance,
            EventKind.TREATY_BROKEN: self._treaty_broken,
            EventKind.TRADE: self._trade,
            EventKind.VASSAL: self._vassal,
            EventKind.DISASTER: self._disaster,
            EventKind.EXTINCTION: self._extinction,
            EventKind.SPLIT: self._split,
            EventKind.COLLAPSE: self._collapse,
            EventKind.SUCCESSION: self._succession,
            EventKind.CULTURE: self._culture,
            EventKind.FAITH: self._faith,
            EventKind.PLACE: self._place,
            EventKind.ZONE: self._zone,
            EventKind.NOTE: self._note,
        }.get(event.kind)
        if handler is None:
            msg = f"event {event.id}: kind {event.kind.value!r} is not supported yet"
            raise InvalidEventError(msg)
        handler(event)
        self.now = event.time

    def _note(self, event: Event) -> None:
        del event

    def _founding(self, e: Event) -> None:
        (pid,) = self._actors(e, 1)
        if pid not in self.ctx.peoples:
            msg = f"event {e.id}: unknown people {pid!r}"
            raise InvalidEventError(msg)
        if pid in self.peoples:
            msg = f"event {e.id}: {pid} is already founded"
            raise InvalidEventError(msg)
        region = self._free_region(e)
        population = _number(e.payload.get("population"), e, "population")
        if not MIN_FOUNDING_POPULATION <= population <= MAX_POPULATION:
            msg = (
                f"event {e.id}: population must be between "
                f"{MIN_FOUNDING_POPULATION:g} and {MAX_POPULATION:g}"
            )
            raise InvalidEventError(msg)
        self.peoples[pid] = PeopleState(alive=True, population=population, as_of=e.time)
        self._assign(region, pid, e.time)

    def _expansion(self, e: Event) -> None:
        (pid,) = self._actors(e, 1)
        self._require_alive(pid, e)
        region = self._free_region(e)
        by_sea = e.payload.get("by_sea", False)
        if not isinstance(by_sea, bool):
            msg = f"event {e.id}: by_sea must be true or false"
            raise InvalidEventError(msg)
        if "from_region" in e.payload:
            origin = e.payload["from_region"]
            if isinstance(origin, bool) or not isinstance(origin, int):
                msg = f"event {e.id}: from_region must be a region number"
                raise InvalidEventError(msg)
            if not 0 <= origin < len(self.owner) or self.owner[origin] != pid:
                msg = f"event {e.id}: {pid} does not own region {origin}"
                raise InvalidEventError(msg)
        elif by_sea:
            msg = f"event {e.id}: a sea settlement needs from_region"
            raise InvalidEventError(msg)
        self._commit(pid, e.time)
        self._assign(region, pid, e.time)

    def _war_declared(self, e: Event) -> None:
        a, d = self._actors(e, 2)
        self._require_alive(a, e)
        self._require_alive(d, e)
        key = pair_key(a, d)
        if key in self.wars:
            msg = f"event {e.id}: {a} and {d} are already at war"
            raise InvalidEventError(msg)
        if key in self.alliances:
            msg = f"event {e.id}: {a} and {d} are allied; break the treaty first"
            raise InvalidEventError(msg)
        if key in self.trade:
            msg = f"event {e.id}: {a} and {d} trade; close the route first"
            raise InvalidEventError(msg)
        if self.bound(a, d):
            msg = f"event {e.id}: {a} and {d} are suzerain and vassal; release the vassal first"
            raise InvalidEventError(msg)
        intervention = e.payload.get("intervention", False)
        if not isinstance(intervention, bool):
            msg = f"event {e.id}: intervention must be true or false"
            raise InvalidEventError(msg)
        principal = e.payload.get("on_behalf_of")
        if principal is not None and (not isinstance(principal, str) or not self.knows(principal)):
            msg = f"event {e.id}: on_behalf_of must be a known people"
            raise InvalidEventError(msg)
        self.wars[key] = War(aggressor=a, defender=d, started=e.time, name=_war_name(e))

    def _alliance(self, e: Event) -> None:
        a, b = self._actors(e, 2)
        self._require_alive(a, e)
        self._require_alive(b, e)
        key = pair_key(a, b)
        if key in self.wars:
            msg = f"event {e.id}: {a} and {b} are at war and cannot ally"
            raise InvalidEventError(msg)
        if key in self.alliances:
            msg = f"event {e.id}: {a} and {b} are already allied"
            raise InvalidEventError(msg)
        if self.bound(a, b):
            msg = f"event {e.id}: {a} and {b} are suzerain and vassal and cannot ally"
            raise InvalidEventError(msg)
        self.alliances[key] = e.time

    def _treaty_broken(self, e: Event) -> None:
        a, b = self._actors(e, 2)
        key = pair_key(a, b)
        if key not in self.alliances:
            msg = f"event {e.id}: {a} and {b} are not allied"
            raise InvalidEventError(msg)
        reason = e.payload.get("reason", "")
        if not isinstance(reason, str):
            msg = f"event {e.id}: reason must be text"
            raise InvalidEventError(msg)
        del self.alliances[key]
        self.last_treaty_end[key] = e.time

    def _trade(self, e: Event) -> None:
        a, b = self._actors(e, 2)
        key = pair_key(a, b)
        action = e.payload.get("action")
        reason = e.payload.get("reason", "")
        if not isinstance(reason, str):
            msg = f"event {e.id}: reason must be text"
            raise InvalidEventError(msg)
        if action == "open":
            self._require_alive(a, e)
            self._require_alive(b, e)
            if key in self.wars:
                msg = f"event {e.id}: {a} and {b} are at war and cannot trade"
                raise InvalidEventError(msg)
            if key in self.trade:
                msg = f"event {e.id}: {a} and {b} already trade"
                raise InvalidEventError(msg)
            self._commit_line(a, e.time)  # growth up to now happens at the old capacity
            self._commit_line(b, e.time)
            self.trade[key] = e.time
        elif action == "close":
            if key not in self.trade:
                msg = f"event {e.id}: {a} and {b} do not trade"
                raise InvalidEventError(msg)
            for pid in (a, b):
                if self.is_alive(pid):
                    self._commit_line(pid, e.time)
            del self.trade[key]
        else:
            msg = f"event {e.id}: action must be 'open' or 'close'"
            raise InvalidEventError(msg)

    def bound(self, a: str, b: str) -> bool:
        """Is one of the two the other's vassal?"""
        return self.suzerain_of(a) == b or self.suzerain_of(b) == a

    def _vassal(self, e: Event) -> None:
        suzerain, vassal = self._actors(e, 2)
        reason = e.payload.get("reason", "")
        if not isinstance(reason, str):
            msg = f"event {e.id}: reason must be text"
            raise InvalidEventError(msg)
        action = e.payload.get("action")
        if action == "submit":
            self._require_alive(suzerain, e)
            self._require_alive(vassal, e)
            problem = self.submit_refusal(suzerain, vassal)
            if problem:
                msg = f"event {e.id}: {problem}"
                raise InvalidEventError(msg)
            self._commit_line(suzerain, e.time)  # growth up to now happens at the old capacity
            self._commit_line(vassal, e.time)
            self.vassals[vassal] = (suzerain, e.time)
        elif action == "release":
            if self.suzerain_of(vassal) != suzerain:
                msg = f"event {e.id}: {vassal} is not a vassal of {suzerain}"
                raise InvalidEventError(msg)
            self._commit_line(suzerain, e.time)
            self._commit_line(vassal, e.time)
            del self.vassals[vassal]
        else:
            msg = f"event {e.id}: action must be 'submit' or 'release'"
            raise InvalidEventError(msg)

    def can_submit(self, suzerain: str, vassal: str, *, war_over: bool = False) -> bool:
        """Could ``vassal`` bow to ``suzerain`` now (the rules a ``submit`` event is held to)?

        ``war_over`` judges it as if their own war had just ended (the engine asks this while
        resolving that war).
        """
        return self.submit_refusal(suzerain, vassal, war_over=war_over) is None

    def submit_refusal(self, suzerain: str, vassal: str, *, war_over: bool = False) -> str | None:
        """Why ``vassal`` could not bow to ``suzerain`` now, or None if it could."""
        key = pair_key(suzerain, vassal)
        if vassal in self.vassals:
            return f"{vassal} already serves a suzerain"
        if self.vassals_of(vassal):
            return f"{vassal} holds vassals of its own"
        if suzerain in self.vassals:
            return f"{suzerain} is itself a vassal"
        if len(self.vassals_of(suzerain)) >= MAX_VASSALS:
            return f"{suzerain} already holds {MAX_VASSALS} vassals"
        if key in self.wars and not war_over:
            return f"{suzerain} and {vassal} are at war"
        if key in self.alliances:
            return f"{suzerain} and {vassal} are allied; break the treaty first"
        return None

    def _disaster(self, e: Event) -> None:
        for pid in e.actors:
            self._require_alive(pid, e)
        epicentre = e.region
        if epicentre is None or not 0 <= epicentre < len(self.owner):
            msg = f"event {e.id}: a disaster needs an epicentre region"
            raise InvalidEventError(msg)
        if e.payload.get("type") not in DISASTER_TYPES:
            msg = f"event {e.id}: type must be one of {DISASTER_TYPES}"
            raise InvalidEventError(msg)
        severity = _number(e.payload.get("severity"), e, "severity")
        if not 0.0 <= severity <= 1.0 or not math.isfinite(severity):
            msg = f"event {e.id}: severity must be between 0 and 1"
            raise InvalidEventError(msg)
        hit = _int_list(e.payload.get("regions", []), e, "regions")
        lost = _int_list(e.payload.get("lost_regions", []), e, "lost_regions")
        if len(set(hit)) != len(hit) or len(set(lost)) != len(lost):
            msg = f"event {e.id}: duplicate regions"
            raise InvalidEventError(msg)
        if any(not 0 <= r < len(self.owner) for r in hit):
            msg = f"event {e.id}: regions must exist"
            raise InvalidEventError(msg)
        if not set(lost) <= set(hit) | {epicentre}:
            msg = f"event {e.id}: lost_regions must be among the regions hit"
            raise InvalidEventError(msg)
        for region in lost:
            owner = self.owner[region]
            if owner is not None and owner not in e.actors:
                msg = f"event {e.id}: {owner} loses region {region} but is not an actor"
                raise InvalidEventError(msg)
        ruins = self._ruins(e, hit, epicentre, lost)
        scars = self._scars(e, hit, epicentre)
        casualties = self._casualty_fractions(e)

        for pid in e.actors:
            self._commit(pid, e.time)
        for region in scars:  # (a scar changes what the holder's land supports: growth first)
            holder = self.owner[region]
            if (
                holder is not None
            ):  # (and its suzerain, whose tribute follows the holder's capacity)
                self._commit_line(holder, e.time)
        for pid, fraction in casualties.items():
            self.peoples[pid].population *= 1.0 - fraction
        for region in lost:
            if self.owner[region] is not None:
                self._release(region, e.time)
        for region, until in ruins.items():
            self.ruined_until[region] = max(until, self.ruined_until.get(region, -math.inf))
        for region, scar in scars.items():
            self.scars[region] = scar

    def _ruins(self, e: Event, hit: list[int], epicentre: int, lost: list[int]) -> dict[int, float]:
        raw = e.payload.get("ruins", {})
        if not isinstance(raw, dict):
            msg = f"event {e.id}: ruins must be an object"
            raise InvalidEventError(msg)
        ruins: dict[int, float] = {}
        for key, value in raw.items():
            if not _REGION_KEY.fullmatch(key) or int(key) not in {*hit, epicentre}:
                msg = f"event {e.id}: ruins must be among the regions hit"
                raise InvalidEventError(msg)
            until = _number(value, e, f"ruins[{key}]")
            if not math.isfinite(until) or until <= e.time:
                msg = f"event {e.id}: a ruin must recover after the disaster"
                raise InvalidEventError(msg)
            ruins[int(key)] = until
        if ruins and not set(lost) <= ruins.keys():
            msg = f"event {e.id}: every lost region must be listed in ruins"
            raise InvalidEventError(msg)
        return ruins

    def _scars(self, e: Event, hit: list[int], epicentre: int) -> dict[int, Scar]:
        raw = e.payload.get("scars", {})
        if not isinstance(raw, dict):
            msg = f"event {e.id}: scars must be an object"
            raise InvalidEventError(msg)
        allowed = {*hit, epicentre}
        scars: dict[int, Scar] = {}
        for key, value in raw.items():
            if not _REGION_KEY.fullmatch(key) or int(key) not in allowed:
                msg = f"event {e.id}: scars must be among the regions hit"
                raise InvalidEventError(msg)
            if not isinstance(value, dict) or value.keys() - {"kind", "from", "until", "strength"}:
                msg = f"event {e.id}: scars[{key}] must be {{kind, from, until, strength}}"
                raise InvalidEventError(msg)
            kind = value.get("kind")
            if kind not in SCAR_KINDS:
                msg = f"event {e.id}: scars[{key}].kind must be one of {SCAR_KINDS}"
                raise InvalidEventError(msg)
            since = _number(value.get("from"), e, f"scars[{key}].from")
            strength = _number(value.get("strength"), e, f"scars[{key}].strength")
            until_raw = value.get("until")
            until = None if until_raw is None else _number(until_raw, e, f"scars[{key}].until")
            if not math.isfinite(since) or since > e.time:
                msg = f"event {e.id}: a scar cannot start after its disaster"
                raise InvalidEventError(msg)
            if until is not None and (not math.isfinite(until) or until <= since):
                msg = f"event {e.id}: a scar must end after it starts (or never)"
                raise InvalidEventError(msg)
            if not 0.0 <= strength <= 1.0 or not math.isfinite(strength):
                msg = f"event {e.id}: a scar's strength must be between 0 and 1"
                raise InvalidEventError(msg)
            scars[int(key)] = Scar(str(kind), since, until, strength)
        return scars

    def _casualty_fractions(self, e: Event) -> dict[str, float]:
        raw = e.payload.get("casualties", {})
        if not isinstance(raw, dict):
            msg = f"event {e.id}: casualties must be an object"
            raise InvalidEventError(msg)
        result: dict[str, float] = {}
        for pid, value in raw.items():
            fraction = _number(value, e, f"casualties[{pid}]")
            if pid not in e.actors or not 0.0 <= fraction < 1.0 or not math.isfinite(fraction):
                msg = f"event {e.id}: invalid casualty entry for {pid!r}"
                raise InvalidEventError(msg)
            result[pid] = fraction
        return result

    def _war_ended(self, e: Event) -> None:
        a, d = self._actors(e, 2)
        key = pair_key(a, d)
        war = self.wars.get(key)
        if war is None or war.aggressor != a:
            msg = f"event {e.id}: no war with aggressor {a} against {d}"
            raise InvalidEventError(msg)
        outcome = e.payload.get("outcome")
        if outcome not in OUTCOMES:
            msg = f"event {e.id}: outcome must be one of {OUTCOMES}"
            raise InvalidEventError(msg)
        winner, loser = _winner_loser(e, outcome, a, d)
        taken = _int_list(e.payload.get("regions_taken", []), e, "regions_taken")
        if taken and winner is None:
            msg = f"event {e.id}: a stalemate cannot take regions"
            raise InvalidEventError(msg)
        casualties = _fractions(e.payload.get("casualties", {}), e, key)
        for region in taken:
            if not (0 <= region < len(self.owner)) or self.owner[region] != loser:
                msg = f"event {e.id}: region {region} does not belong to {loser}"
                raise InvalidEventError(msg)
        if len(set(taken)) != len(taken):
            msg = f"event {e.id}: duplicate regions taken"
            raise InvalidEventError(msg)

        self._commit(a, e.time)
        self._commit(d, e.time)
        for pid, fraction in casualties.items():
            self.peoples[pid].population *= 1.0 - fraction
        for region in taken:
            assert winner is not None  # noqa: S101  (validated above)
            self._release(region, e.time)
            self._assign(region, winner, e.time)
        del self.wars[key]
        self.last_war_end[key] = e.time

    def _succession(self, e: Event) -> None:
        (pid,) = self._actors(e, 1)
        self._require_alive(pid, e)
        if e.payload.get("reason") not in SUCCESSION_REASONS:
            msg = f"event {e.id}: reason must be one of {SUCCESSION_REASONS}"
            raise InvalidEventError(msg)
        figure = e.payload.get("figure")
        if not isinstance(figure, dict):
            msg = f"event {e.id}: a succession needs a figure"
            raise InvalidEventError(msg)
        ident, name, number, epithet = (
            figure.get("id"),
            clean_name(figure.get("name")),
            figure.get("number", 1),
            figure.get("epithet"),
        )
        if not (isinstance(ident, str) and _FIGURE_ID.fullmatch(ident)):
            msg = f"event {e.id}: the figure needs an id of letters, digits, - or _"
            raise InvalidEventError(msg)
        if name is None:
            msg = f"event {e.id}: the figure needs a name"
            raise InvalidEventError(msg)
        if not (isinstance(number, int) and not isinstance(number, bool) and 1 <= number <= 999):
            msg = f"event {e.id}: the figure's number must be a whole number from 1 to 999"
            raise InvalidEventError(msg)
        kept = clean_name(epithet)
        if epithet is not None and kept is None:
            msg = f"event {e.id}: the figure's epithet must be short text"
            raise InvalidEventError(msg)
        gift, renown = figure.get("gift"), figure.get("renown")
        if gift is None and renown is None:
            self.rulers[pid] = Ruler(ident, name, number, kept, e.time)
            return
        gifted = clean_gift(gift, renown)
        if gifted is None:
            msg = f"event {e.id}: a key figure needs a gift from {GIFTS} and a renown of 0.5 to 1"
            raise InvalidEventError(msg)
        self.rulers[pid] = Ruler(ident, name, number, kept, e.time, gifted[0], gifted[1])

    def _culture(self, e: Event) -> None:
        (pid,) = self._actors(e, 1)
        self._require_alive(pid, e)
        if e.payload.get("reason") not in CULTURE_REASONS:
            msg = f"event {e.id}: reason must be one of {CULTURE_REASONS}"
            raise InvalidEventError(msg)
        raw = e.payload.get("culture")
        if not isinstance(raw, dict):
            msg = f"event {e.id}: a culture event needs a culture"
            raise InvalidEventError(msg)
        ident = raw.get("id")
        if not (isinstance(ident, str) and _FIGURE_ID.fullmatch(ident)):
            msg = f"event {e.id}: the culture needs an id of letters, digits, - or _"
            raise InvalidEventError(msg)
        if ident not in self.cultures:  # an unknown id defines the culture
            name = clean_name(raw.get("name"))
            if name is None:
                msg = f"event {e.id}: a new culture needs a name"
                raise InvalidEventError(msg)
            parent = raw.get("parent")
            if parent is not None and not (isinstance(parent, str) and parent in self.cultures):
                msg = f"event {e.id}: the culture's parent is not a known culture"
                raise InvalidEventError(msg)
            listed = raw.get("customs", [])
            if not (isinstance(listed, list) and len(listed) <= MAX_CUSTOMS):
                msg = f"event {e.id}: customs must be a short list of short texts"
                raise InvalidEventError(msg)
            customs = tuple(c for c in (clean_name(x) for x in listed) if c)
            if len(customs) != len(listed):
                msg = f"event {e.id}: customs must be a short list of short texts"
                raise InvalidEventError(msg)
            self.cultures[ident] = Culture(ident, name, parent, customs)
        if e.region is None:
            self.culture_of[pid] = ident
            return
        # A regional drift: the people keeps its own culture; these provinces grow apart.
        if e.payload.get("reason") != "drift":
            msg = f"event {e.id}: a regional culture can only be a drift"
            raise InvalidEventError(msg)
        listed_regions = e.payload.get("regions")
        if not (
            isinstance(listed_regions, list)
            and e.region in listed_regions
            and len(set(listed_regions)) == len(listed_regions)
            and all(
                isinstance(r, int) and not isinstance(r, bool) and self.owner_is(r, pid)
                for r in listed_regions
            )
        ):
            msg = f"event {e.id}: a regional culture needs regions the people holds"
            raise InvalidEventError(msg)
        for region in listed_regions:
            assert isinstance(region, int)  # noqa: S101 (checked above)
            self.regional_cultures[region] = (ident, pid)

    def owner_is(self, region: int, pid: str) -> bool:
        """Does ``pid`` hold ``region`` (False for a region off the map)?"""
        return 0 <= region < len(self.owner) and self.owner[region] == pid

    def regional_culture_of(self, region: int) -> str | None:
        """The regional culture of ``region`` while the people it drifted within still holds it.

        Derived from who holds the region now, never stored: a conquered or seceded province falls
        back to its new holder's culture. It is lore only; ``kinship`` never reads it.
        """
        entry = self.regional_cultures.get(region)
        return entry[0] if entry is not None and self.owner_is(region, entry[1]) else None

    def regional_culture_of_all(self, regions: Sequence[int]) -> str | None:
        """The regional culture most of ``regions`` stand in, if more than half of them share one.

        What a breakaway province carries with it: read *before* the split is applied, because
        once the child holds the regions the old holder's regional culture no longer stands there.
        """
        counts: dict[str, int] = {}
        for region in regions:
            ident = self.regional_culture_of(region)
            if ident is not None:
                counts[ident] = counts.get(ident, 0) + 1
        if not counts:
            return None
        best = min(counts, key=lambda ident: (-counts[ident], ident))
        return best if counts[best] * 2 > len(regions) else None

    def kinship(self, a: str, b: str) -> float:
        """How close two peoples' cultures are: 1 the same, 0.5 related (a common ancestor), else 0.

        Pure and deterministic; it is the only way a culture reaches the rules.
        """
        ca, cb = self.culture_of.get(a), self.culture_of.get(b)
        if ca is None or cb is None:
            return 0.0
        if ca == cb:
            return 1.0
        return 0.5 if set(self.lineage(ca)) & set(self.lineage(cb)) else 0.0

    def places_in(self, region: int) -> list[Place]:
        """Every place founded in ``region`` (ruined ones too), oldest first, in id order."""
        return sorted(
            (p for p in self.places.values() if p.region == region), key=lambda p: (p.founded, p.id)
        )

    def standing_in(self, region: int) -> list[Place]:
        """The places in ``region`` that have not fallen."""
        return [p for p in self.places_in(region) if p.fell is None]

    def _place(self, e: Event) -> None:
        action = e.payload.get("action")
        if action not in PLACE_ACTIONS:
            msg = f"event {e.id}: action must be one of {PLACE_ACTIONS}"
            raise InvalidEventError(msg)
        region = e.region
        if region is None or not 0 <= region < len(self.owner):
            msg = f"event {e.id}: a place event needs a region on the map"
            raise InvalidEventError(msg)
        if action == "fall":
            self._place_falls(e, region)
            return
        (pid,) = self._actors(e, 1)
        self._require_alive(pid, e)
        raw = e.payload.get("place")
        if not isinstance(raw, dict):
            msg = f"event {e.id}: a place event needs a place"
            raise InvalidEventError(msg)
        ident, kind = raw.get("id"), raw.get("kind")
        if not (isinstance(ident, str) and _FIGURE_ID.fullmatch(ident)):
            msg = f"event {e.id}: the place needs an id of letters, digits, - or _"
            raise InvalidEventError(msg)
        if ident in self.places:
            msg = f"event {e.id}: a place with id {ident} already exists"
            raise InvalidEventError(msg)
        name = clean_name(raw.get("name"))
        if name is None:
            msg = f"event {e.id}: the place needs a name"
            raise InvalidEventError(msg)
        if kind not in PLACE_KINDS:
            msg = f"event {e.id}: kind must be one of {PLACE_KINDS}"
            raise InvalidEventError(msg)
        if len(self.places_in(region)) >= MAX_PLACES_PER_REGION:
            msg = f"event {e.id}: region {region} already holds {MAX_PLACES_PER_REGION} places"
            raise InvalidEventError(msg)
        self._commit_region(region, e.time)  # (growth up to now used the old capacity)
        self.places[ident] = Place(ident, name, str(kind), region, pid, e.time)
        self._refresh_boost(region)

    def _place_falls(self, e: Event, region: int) -> None:
        if len(e.actors) > 1:
            msg = f"event {e.id}: a fall names at most one people"
            raise InvalidEventError(msg)
        ident, cause = e.payload.get("place_id"), e.payload.get("cause")
        place = self.places.get(ident) if isinstance(ident, str) else None
        if place is None:
            msg = f"event {e.id}: place_id must name a known place"
            raise InvalidEventError(msg)
        if place.fell is not None:
            msg = f"event {e.id}: {place.name} has already fallen"
            raise InvalidEventError(msg)
        if place.region != region:
            msg = f"event {e.id}: {place.name} is not in region {region}"
            raise InvalidEventError(msg)
        if cause not in PLACE_CAUSES:
            msg = f"event {e.id}: cause must be one of {PLACE_CAUSES}"
            raise InvalidEventError(msg)
        self._commit_region(region, e.time)
        self.places[place.id] = replace(place, fell=e.time, fell_cause=str(cause))
        self._refresh_boost(region)

    def _zone(self, e: Event) -> None:
        if e.actors:
            msg = f"event {e.id}: a zone event names no peoples"
            raise InvalidEventError(msg)
        action = e.payload.get("action")
        if action not in ZONE_ACTIONS:
            msg = f"event {e.id}: action must be one of {ZONE_ACTIONS}"
            raise InvalidEventError(msg)
        regions = _int_list(e.payload.get("regions"), e, "regions")
        if not regions or len(regions) > MAX_ZONE_REGIONS or len(set(regions)) != len(regions):
            msg = f"event {e.id}: a zone names between 1 and {MAX_ZONE_REGIONS} distinct regions"
            raise InvalidEventError(msg)
        if any(not 0 <= r < len(self.owner) for r in regions):
            msg = f"event {e.id}: regions must exist"
            raise InvalidEventError(msg)
        if e.region is not None and e.region not in regions:
            msg = f"event {e.id}: the zone's region must be one of its regions"
            raise InvalidEventError(msg)
        if action == "clear":
            changed = {
                r: Scar("dead", scar.since, e.time, scar.strength)
                for r in regions
                if (scar := self.scar_at(r, e.time)) is not None and scar.kind == "dead"
            }
            if not changed:
                msg = f"event {e.id}: no dead zone stands on those regions"
                raise InvalidEventError(msg)
        else:
            strength = _number(e.payload.get("strength"), e, "strength")
            if not math.isfinite(strength) or not 0.0 < strength <= 1.0:
                msg = f"event {e.id}: a zone's strength must be above 0 and at most 1"
                raise InvalidEventError(msg)
            until_raw = e.payload.get("until")
            until = None if until_raw is None else _number(until_raw, e, "until")
            if until is not None and (not math.isfinite(until) or until <= e.time):
                msg = f"event {e.id}: a zone must end after it starts (or never)"
                raise InvalidEventError(msg)
            label = e.payload.get("label")
            if label is not None and not isinstance(label, str):
                msg = f"event {e.id}: a zone's label must be text"
                raise InvalidEventError(msg)
            changed = {r: Scar("dead", e.time, until, strength) for r in regions}
        for region in changed:  # (a zone changes what the holder's land supports: growth first)
            holder = self.owner[region]
            if holder is not None:
                self._commit_line(holder, e.time)
        self.scars.update(changed)

    def _commit_region(self, region: int, time: float) -> None:
        """Fold growth into whoever holds ``region`` before a place changes its capacity.

        Skipped when ``place_effect`` is 0, where places change no number, so the off path commits
        at exactly the times it always did.
        """
        owner = self.owner[region]
        if owner is not None and self.ctx.params.place_effect > 0.0:
            self._commit_line(owner, time)

    def _refresh_boost(self, region: int) -> None:
        weights = [PLACE_WEIGHT.get(p.kind, 0.0) for p in self.standing_in(region)]
        best = max(weights, default=0.0)
        if best > 0.0:
            self.place_boost[region] = best
        else:
            self.place_boost.pop(region, None)

    def _faith(self, e: Event) -> None:
        (pid,) = self._actors(e, 1)
        self._require_alive(pid, e)
        action, via = e.payload.get("action"), e.payload.get("via")
        if action not in FAITH_ACTIONS:
            msg = f"event {e.id}: action must be one of {FAITH_ACTIONS}"
            raise InvalidEventError(msg)
        if via not in FAITH_VIAS:
            msg = f"event {e.id}: via must be one of {FAITH_VIAS}"
            raise InvalidEventError(msg)
        if action == "forsake":
            if pid not in self.faith_of:
                msg = f"event {e.id}: {pid} has no faith to forsake"
                raise InvalidEventError(msg)
            del self.faith_of[pid]
            return
        raw = e.payload.get("faith")
        if not isinstance(raw, dict):
            msg = f"event {e.id}: a {action} event needs a faith"
            raise InvalidEventError(msg)
        ident = raw.get("id")
        if not (isinstance(ident, str) and _FIGURE_ID.fullmatch(ident)):
            msg = f"event {e.id}: the faith needs an id of letters, digits, - or _"
            raise InvalidEventError(msg)
        if action == "adopt":
            if ident not in self.faiths:
                msg = f"event {e.id}: {ident} is not a known faith"
                raise InvalidEventError(msg)
            self.faith_of[pid] = ident
            return
        if ident in self.faiths:
            msg = f"event {e.id}: a faith with id {ident} already exists"
            raise InvalidEventError(msg)
        name = clean_name(raw.get("name"))
        if name is None:
            msg = f"event {e.id}: a new faith needs a name"
            raise InvalidEventError(msg)
        parent = raw.get("parent")
        if action == "schism" and not (isinstance(parent, str) and parent in self.faiths):
            msg = f"event {e.id}: a schism needs a known parent faith"
            raise InvalidEventError(msg)
        if action == "found" and parent is not None:
            msg = f"event {e.id}: a founded faith has no parent (use a schism)"
            raise InvalidEventError(msg)
        listed = raw.get("tenets", [])
        if not (isinstance(listed, list) and len(listed) <= MAX_TENETS):
            msg = f"event {e.id}: tenets must be a short list of short texts"
            raise InvalidEventError(msg)
        tenets = tuple(t for t in (clean_name(x) for x in listed) if t)
        if len(tenets) != len(listed):
            msg = f"event {e.id}: tenets must be a short list of short texts"
            raise InvalidEventError(msg)
        self.faiths[ident] = Faith(ident, name, parent if isinstance(parent, str) else None, tenets)
        self.faith_of[pid] = ident

    def faith_lineage(self, faith: str) -> list[str]:
        """The faith and every faith it split from, root first (cut at a repeat)."""
        chain: list[str] = []
        current: str | None = faith
        while current is not None and current not in chain and current in self.faiths:
            chain.append(current)
            current = self.faiths[current].parent
        return chain[::-1]

    def bond(self, a: str, b: str) -> float:
        """How two peoples' faiths stand: 1 the same faith, -1 a faith and the heresy that split
        from it (or two heresies of one faith), -0.5 unrelated faiths, 0 if either has none.

        Pure and deterministic; with ``kinship`` it is the only way religion reaches the rules.
        """
        fa, fb = self.faith_of.get(a), self.faith_of.get(b)
        if fa is None or fb is None:
            return 0.0
        if fa == fb:
            return 1.0
        return -1.0 if set(self.faith_lineage(fa)) & set(self.faith_lineage(fb)) else -0.5

    def lineage(self, culture: str) -> list[str]:
        """The culture and every ancestor it drifted from, root first (cut at a repeat)."""
        chain: list[str] = []
        current: str | None = culture
        while current is not None and current not in chain and current in self.cultures:
            chain.append(current)
            current = self.cultures[current].parent
        return chain[::-1]

    def _extinction(self, e: Event) -> None:
        (pid,) = self._actors(e, 1)
        self._require_alive(pid, e)
        self._end_people(pid, e.time)

    def _end_people(self, pid: str, time: float) -> None:
        """A people ceases to exist: its land is freed and its wars, treaties and routes end."""
        for region in sorted(self.regions_of.get(pid, ())):
            self._release(region, time)
        state = self.peoples[pid]
        self.rulers.pop(pid, None)
        self.culture_of.pop(pid, None)
        self.faith_of.pop(pid, None)
        state.alive = False
        state.population = 0.0
        state.as_of = time
        for key in [k for k in self.wars if pid in k]:
            del self.wars[key]
        for key in [k for k in self.alliances if pid in k]:
            del self.alliances[key]
        for key in [k for k in self.trade if pid in k]:
            (partner,) = key - {pid}
            self._commit_line(partner, time)  # their growth so far used the route's capacity
            del self.trade[key]
        for vassal in self.vassals_of(pid):  # its vassals are free (they paid it tribute so far)
            self._commit(vassal, time)
            del self.vassals[vassal]
        self.vassals.pop(pid, None)  # (its suzerain was committed as the land was released)

    def _split(self, e: Event) -> None:
        parent, child_id = self._actors(e, 2)
        self._require_alive(parent, e)
        child = self._newborn(e, e.payload.get("child"), child_id)
        cause = e.payload.get("cause")
        if cause not in SPLIT_CAUSES:
            msg = f"event {e.id}: cause must be one of {SPLIT_CAUSES}"
            raise InvalidEventError(msg)
        regions = self._breakaway(e, parent, e.payload.get("regions"))
        if len(regions) >= len(self.regions_of.get(parent, ())):
            msg = f"event {e.id}: {parent} must keep at least one region"
            raise InvalidEventError(msg)
        share = self._share(e, e.payload.get("population_share"))
        self._check_newborn_population(e, self.population_at(parent, e.time) * share)
        self._commit(parent, e.time)
        self._spawn(parent, child, regions, share, e.time)
        if cause == "civil_war":
            self.wars[pair_key(child.id, parent)] = War(child.id, parent, e.time, _war_name(e))

    def _collapse(self, e: Event) -> None:
        if not 3 <= len(e.actors) <= MAX_SUCCESSORS + 1:
            msg = f"event {e.id}: a collapse needs a parent and 2 to {MAX_SUCCESSORS} successors"
            raise InvalidEventError(msg)
        parent, *child_ids = e.actors
        self._require_alive(parent, e)
        listed = e.payload.get("children")
        if not isinstance(listed, list) or len(listed) != len(child_ids):
            msg = f"event {e.id}: children must list one entry per successor actor"
            raise InvalidEventError(msg)
        parent_population = self.population_at(parent, e.time)
        plans: list[tuple[People, list[int], float]] = []
        taken: set[int] = set()
        for child_id, entry in zip(child_ids, listed, strict=True):
            if not isinstance(entry, dict):
                msg = f"event {e.id}: each successor must be an object"
                raise InvalidEventError(msg)
            child = self._newborn(e, entry.get("child"), child_id)
            if any(
                child.id == p.id or child.name.casefold() == p.name.casefold() for p, _, _ in plans
            ):
                msg = f"event {e.id}: successors need distinct ids and names"
                raise InvalidEventError(msg)
            regions = self._breakaway(e, parent, entry.get("regions"))
            if taken & set(regions):
                msg = f"event {e.id}: successors cannot share a region"
                raise InvalidEventError(msg)
            taken |= set(regions)
            share = self._share(e, entry.get("population_share"))
            self._check_newborn_population(e, parent_population * share)
            plans.append((child, regions, share))
        if sum(share for _, _, share in plans) > 1.0 + 1e-9:
            msg = f"event {e.id}: successors cannot take more than all of the population"
            raise InvalidEventError(msg)
        self._commit(parent, e.time)
        for child, regions, share in plans:
            self._spawn(parent, child, regions, share, e.time, of=parent_population)
        if not self.regions_of.get(parent):
            self._end_people(parent, e.time)

    def _newborn(self, e: Event, raw: JsonValue | None, expected_id: str) -> People:
        try:
            child = parse_child(raw)
        except ValueError as exc:
            msg = f"event {e.id}: {exc}"
            raise InvalidEventError(msg) from exc
        if child.id != expected_id:
            msg = f"event {e.id}: the new people's id must match its actor entry"
            raise InvalidEventError(msg)
        if self.knows(child.id) or child.id in self.peoples:
            msg = f"event {e.id}: a people called {child.id!r} already exists"
            raise InvalidEventError(msg)
        name = child.name.casefold()
        if any(
            p.name.casefold() == name
            for p in (*self.ctx.peoples.values(), *self.extra_peoples.values())
        ):
            msg = f"event {e.id}: another people already has that name"
            raise InvalidEventError(msg)
        if len(self.ctx.peoples) + len(self.extra_peoples) >= MAX_TOTAL_PEOPLES:
            msg = f"event {e.id}: a world holds at most {MAX_TOTAL_PEOPLES} peoples"
            raise InvalidEventError(msg)
        return child

    def _breakaway(self, e: Event, parent: str, raw: JsonValue | None) -> list[int]:
        regions = _int_list(raw, e, "regions")
        if not regions or len(set(regions)) != len(regions):
            msg = f"event {e.id}: regions must be a non-empty list without repeats"
            raise InvalidEventError(msg)
        for region in regions:
            if not 0 <= region < len(self.owner) or self.owner[region] != parent:
                msg = f"event {e.id}: region {region} does not belong to {parent}"
                raise InvalidEventError(msg)
        return regions

    def _share(self, e: Event, raw: JsonValue | None) -> float:
        share = _number(raw, e, "population_share")
        if not math.isfinite(share) or not 0.0 < share < 1.0:
            msg = f"event {e.id}: population_share must be between 0 and 1"
            raise InvalidEventError(msg)
        return share

    def _check_newborn_population(self, e: Event, population: float) -> None:
        if not MIN_FOUNDING_POPULATION <= population <= MAX_POPULATION:
            msg = f"event {e.id}: a new people needs between 1 and {MAX_POPULATION:g} people"
            raise InvalidEventError(msg)

    def _spawn(
        self,
        parent: str,
        child: People,
        regions: list[int],
        share: float,
        time: float,
        *,
        of: float | None = None,
    ) -> None:
        """Create ``child`` (already validated) with ``regions`` and ``share`` of the population.

        ``of`` is the parent's population the share applies to (default: its current one), so a
        collapse's successors all take their share of the same starting figure.
        """
        base = self.peoples[parent].population if of is None else of
        population = base * share
        self.peoples[parent].population = max(0.0, self.peoples[parent].population - population)
        self.extra_peoples[child.id] = child
        self.peoples[child.id] = PeopleState(alive=True, population=population, as_of=time)
        for region in regions:
            self._release(region, time)
            self._assign(region, child.id, time)

    # ---- helpers -----------------------------------------------------------------------

    def _actors(self, e: Event, count: int) -> tuple[str, ...]:
        if len(e.actors) != count:
            msg = f"event {e.id}: {e.kind.value} needs exactly {count} actor(s)"
            raise InvalidEventError(msg)
        return e.actors

    def _require_alive(self, pid: str, e: Event) -> None:
        if not self.is_alive(pid):
            msg = f"event {e.id}: {pid!r} is not a living people"
            raise InvalidEventError(msg)

    def _free_region(self, e: Event) -> int:
        region = e.region
        if region is None or region >= len(self.owner):
            msg = f"event {e.id}: needs a valid region"
            raise InvalidEventError(msg)
        if self.owner[region] is not None:
            msg = f"event {e.id}: region {region} is already owned by {self.owner[region]}"
            raise InvalidEventError(msg)
        if self.is_ruined(region, e.time):
            until = self.ruined_until[region]
            msg = f"event {e.id}: region {region} lies in ruins until year {until:g}"
            raise InvalidEventError(msg)
        if self.scar_blocks(region, e.time):
            msg = f"event {e.id}: region {region} lies under a lake or dead zone"
            raise InvalidEventError(msg)
        return region

    def _commit(self, pid: str, time: float) -> None:
        """Fold growth up to ``time`` into the stored population (before capacity changes)."""
        state = self.peoples[pid]
        if time == state.as_of:
            return  # nothing to fold; re-committing would only add rounding noise
        state.population = self.population_at(pid, time)
        state.as_of = time

    def _commit_line(self, pid: str, time: float) -> None:
        """``_commit`` for a people and for its suzerain, whose tribute follows its capacity."""
        self._commit(pid, time)
        suzerain = self.suzerain_of(pid)
        if suzerain is not None:
            self._commit(suzerain, time)

    # Ownership changes always go through these two, which commit growth *first* so that
    # growth up to ``time`` is computed at the old capacity. New event kinds cannot forget.

    def _assign(self, region: int, pid: str, time: float) -> None:
        self._commit_line(pid, time)
        self.owner[region] = pid
        self.regions_of.setdefault(pid, set()).add(region)

    def _release(self, region: int, time: float) -> None:
        pid = self.owner[region]
        assert pid is not None  # noqa: S101
        self._commit_line(pid, time)
        self.owner[region] = None
        self.regions_of[pid].discard(region)


def _war_name(e: Event) -> str | None:
    """The war's name from the event's lore, if it is a sensible one (lore is optional)."""
    return clean_name(e.payload.get("war_name"))


def _number(value: JsonValue | None, e: Event, name: str) -> float:
    if isinstance(value, bool) or not isinstance(value, int | float):
        msg = f"event {e.id}: {name} must be a number"
        raise InvalidEventError(msg)
    return float(value)


def _int_list(value: JsonValue | None, e: Event, name: str) -> list[int]:
    if not isinstance(value, list) or not all(
        isinstance(v, int) and not isinstance(v, bool) for v in value
    ):
        msg = f"event {e.id}: {name} must be a list of integers"
        raise InvalidEventError(msg)
    return [v for v in value if isinstance(v, int)]


def _winner_loser(e: Event, outcome: JsonValue, a: str, d: str) -> tuple[str | None, str | None]:
    if outcome == "stalemate":
        return None, None
    winner, loser = (a, d) if outcome == "attacker_victory" else (d, a)
    if e.payload.get("winner") != winner or e.payload.get("loser") != loser:
        msg = f"event {e.id}: winner/loser do not match outcome {outcome!r}"
        raise InvalidEventError(msg)
    return winner, loser


def _fractions(value: JsonValue | None, e: Event, key: frozenset[str]) -> dict[str, float]:
    if not isinstance(value, dict):
        msg = f"event {e.id}: casualties must be an object"
        raise InvalidEventError(msg)
    result: dict[str, float] = {}
    for pid, raw in value.items():
        fraction = _number(raw, e, f"casualties[{pid}]")
        if pid not in key or not 0.0 <= fraction < 1.0 or not math.isfinite(fraction):
            msg = f"event {e.id}: invalid casualty entry for {pid!r}"
            raise InvalidEventError(msg)
        result[pid] = fraction
    return result


def replay(ctx: SimContext, events: Iterable[Event], start: float) -> WorldState:
    """Fold ``events`` (already in chronological order) into a fresh state starting at ``start``."""
    state = WorldState(ctx, start)
    for event in events:
        state.apply(event)
    return state
