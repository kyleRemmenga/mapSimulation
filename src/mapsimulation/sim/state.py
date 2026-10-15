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
           ``ruins`` leave no scar and lost regions are free at once]. Peoples left too small die
           out via a separate extinction event.
war_declared (also) rejected between trading peoples: close the route first;
           rejected between allies: the treaty must be broken first;
           optional payload.intervention (bool) / payload.on_behalf_of (people id); these
           two are informational labels and are not checked against the alliances
war_ended  actors=(aggressor, defender), payload: outcome ("attacker_victory",
           "defender_victory", "stalemate"), winner/loser (people ids, null on
           stalemate), regions_taken [region ids], casualties {people: fraction}
extinction actors=(people,); its remaining regions become unowned
note       ignored
========== ============================================================================

Other kinds raise ``InvalidEventError`` until the simulation supports them.
Coordinates and regions come from ``mapsimulation.regions``.
"""

import math
import re
from collections.abc import Iterable
from dataclasses import dataclass, field

from pydantic import JsonValue

from mapsimulation.mapgrid import Terrain
from mapsimulation.model import Event, EventKind, People, SimParams
from mapsimulation.regions import RegionMap
from mapsimulation.sea import compute_sea_links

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
TRADE_ROUTE_CAP = 3  # routes beyond this add no further capacity (and the engine opens none)
MAX_POPULATION = 1e12
DISASTER_TYPES = (
    "flood", "earthquake", "volcano", "wildfire", "drought", "blizzard", "plague", "meteor",
)  # fmt: skip
OUTCOMES = ("attacker_victory", "defender_victory", "stalemate")


class InvalidEventError(ValueError):
    """An event cannot be applied to the current state."""


def pair_key(a: str, b: str) -> frozenset[str]:
    return frozenset((a, b))


@dataclass(frozen=True)
class SimContext:
    """Immutable inputs shared by every state/engine instance of one simulation."""

    regions: RegionMap
    peoples: dict[str, People]
    params: SimParams
    capacity: tuple[float, ...] = field(init=False)
    sea: tuple[frozenset[int], ...] = field(init=False)  # boat-reachable regions per region
    reach: tuple[frozenset[int], ...] = field(init=False)  # land neighbours plus sea links

    def __post_init__(self) -> None:
        caps = tuple(
            self.params.people_per_cell
            * sum(n * TERRAIN_DENSITY[Terrain(t)] for t, n in enumerate(r.terrain_counts))
            for r in self.regions.regions
        )
        object.__setattr__(self, "capacity", caps)
        sea = compute_sea_links(self.regions, self.params.sea_range)
        object.__setattr__(self, "sea", sea)
        reach = tuple(n | s for n, s in zip(self.regions.neighbors, sea, strict=True))
        object.__setattr__(self, "reach", reach)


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
        self.last_treaty_end: dict[frozenset[str], float] = {}
        self.ruined_until: dict[int, float] = {}  # region -> year it recovers from a disaster

    # ---- queries -----------------------------------------------------------------------

    def is_alive(self, people_id: str) -> bool:
        state = self.peoples.get(people_id)
        return state is not None and state.alive

    def living(self) -> list[str]:
        return sorted(pid for pid, s in self.peoples.items() if s.alive)

    def is_ruined(self, region: int, time: float) -> bool:
        """Is ``region`` still in ruins at ``time`` (so nobody may settle it)?"""
        return self.ruined_until.get(region, -math.inf) > time

    def trade_partners(self, people_id: str) -> list[str]:
        return sorted(next(iter(k - {people_id})) for k in self.trade if people_id in k)

    def capacity_of(self, people_id: str) -> float:
        """Land capacity, plus ``trade_bonus`` per open trade route (up to TRADE_ROUTE_CAP)."""
        land = sum(self.ctx.capacity[r] for r in self.regions_of.get(people_id, ()))
        routes = min(len(self.trade_partners(people_id)), TRADE_ROUTE_CAP)
        return land * (1.0 + self.ctx.params.trade_bonus * routes)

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
            tuple(sorted((tuple(sorted(k)), t) for k, t in self.last_treaty_end.items())),
            tuple(sorted(self.ruined_until.items())),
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
        clone.last_treaty_end = dict(self.last_treaty_end)
        clone.ruined_until = dict(self.ruined_until)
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
            EventKind.DISASTER: self._disaster,
            EventKind.EXTINCTION: self._extinction,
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
        intervention = e.payload.get("intervention", False)
        if not isinstance(intervention, bool):
            msg = f"event {e.id}: intervention must be true or false"
            raise InvalidEventError(msg)
        principal = e.payload.get("on_behalf_of")
        if principal is not None and (
            not isinstance(principal, str) or principal not in self.ctx.peoples
        ):
            msg = f"event {e.id}: on_behalf_of must be a known people"
            raise InvalidEventError(msg)
        self.wars[key] = War(aggressor=a, defender=d, started=e.time)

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
            self._commit(a, e.time)  # growth up to now happens at the old capacity
            self._commit(b, e.time)
            self.trade[key] = e.time
        elif action == "close":
            if key not in self.trade:
                msg = f"event {e.id}: {a} and {b} do not trade"
                raise InvalidEventError(msg)
            for pid in (a, b):
                if self.is_alive(pid):
                    self._commit(pid, e.time)
            del self.trade[key]
        else:
            msg = f"event {e.id}: action must be 'open' or 'close'"
            raise InvalidEventError(msg)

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
        casualties = self._casualty_fractions(e)

        for pid in e.actors:
            self._commit(pid, e.time)
        for pid, fraction in casualties.items():
            self.peoples[pid].population *= 1.0 - fraction
        for region in lost:
            if self.owner[region] is not None:
                self._release(region, e.time)
        for region, until in ruins.items():
            self.ruined_until[region] = max(until, self.ruined_until.get(region, -math.inf))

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

    def _extinction(self, e: Event) -> None:
        (pid,) = self._actors(e, 1)
        self._require_alive(pid, e)
        for region in sorted(self.regions_of.get(pid, ())):
            self._release(region, e.time)
        state = self.peoples[pid]
        state.alive = False
        state.population = 0.0
        state.as_of = e.time
        for key in [k for k in self.wars if pid in k]:
            del self.wars[key]
        for key in [k for k in self.alliances if pid in k]:
            del self.alliances[key]
        for key in [k for k in self.trade if pid in k]:
            (partner,) = key - {pid}
            self._commit(partner, e.time)  # their growth so far used the route's capacity
            del self.trade[key]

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
        return region

    def _commit(self, pid: str, time: float) -> None:
        """Fold growth up to ``time`` into the stored population (before capacity changes)."""
        state = self.peoples[pid]
        if time == state.as_of:
            return  # nothing to fold; re-committing would only add rounding noise
        state.population = self.population_at(pid, time)
        state.as_of = time

    # Ownership changes always go through these two, which commit growth *first* so that
    # growth up to ``time`` is computed at the old capacity. New event kinds cannot forget.

    def _assign(self, region: int, pid: str, time: float) -> None:
        self._commit(pid, time)
        self.owner[region] = pid
        self.regions_of.setdefault(pid, set()).add(region)

    def _release(self, region: int, time: float) -> None:
        pid = self.owner[region]
        assert pid is not None  # noqa: S101
        self._commit(pid, time)
        self.owner[region] = None
        self.regions_of[pid].discard(region)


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
