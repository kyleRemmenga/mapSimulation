"""Seeded, event-driven history engine.

Time advances from one scheduled occurrence to the next (not in fixed ticks). Two kinds
of occurrences are scheduled in a priority queue:

- ``act``: a living people makes a decision (expand into free land, or go to war). Each
  people's decisions arrive as a Poisson process whose rate depends on its traits.
- ``resolve``: an ongoing war ends, with an outcome weighted by the combatants' strength.

Every decision becomes an ``Event`` that is applied through ``WorldState.apply`` (the same
reducer used to replay saved history), so the engine can never produce an event the reducer
would reject, and the live state always equals the fold of the emitted events.

All randomness comes from the ``random.Random`` passed in; the same context, seed and
time span always yield the identical event list.

A war still open at ``end`` leaves a ``war_declared`` event with no matching ``war_ended``.
Engine event ids are ``e000001``, ``e000002``, ... in emission order.
"""

import heapq
import math
import random
from dataclasses import dataclass, field
from typing import Literal

from pydantic import JsonValue

from mapsimulation.model import Event, EventKind, People
from mapsimulation.sim.state import MAX_POPULATION, SimContext, WorldState, pair_key


def _p(pid: str) -> str:
    return "{people:" + pid + "}"


def _r(region: int) -> str:
    return "{region:" + str(region) + "}"


_LISTED_REGIONS = 4  # keeps log lines far below the 2,000-character limit on huge conquests


def _taking(taken: list[int]) -> str:
    """ ", taking A, B and 12 other regions" - the full list is in the event payload."""
    if not taken:
        return ""
    shown = [_r(r) for r in sorted(taken)[:_LISTED_REGIONS]]
    rest = len(taken) - len(shown)
    if rest > 0:
        return f", taking {', '.join(shown)} and {rest} other region{'s' if rest > 1 else ''}"
    if len(shown) > 1:
        return f", taking {', '.join(shown[:-1])} and {shown[-1]}"
    return f", taking {shown[0]}"


# Decisions come _MIN_ACTION_RATE..(_MIN_ACTION_RATE + 1) times as often as the mean
# interval, depending on how aggressive/expansionist a people is (0.5x..1.5x).
_MIN_ACTION_RATE = 0.5
_MAX_STRENGTH_ODDS = 10.0
_SEA_WAR_WEIGHT = 0.35  # a rival reachable only by boat is this much less likely a target
_SEA_SETTLER_BASE = 0.3  # even a non-expansionist people sails at this share of the chance
_DIPLOMACY_DAMPING = 0.8  # max share of war chance a perfectly diplomatic people forgoes
_OVERWHELMING = 0.99  # win probability above which a victor may annihilate a people's last land
_WAR_LOSER_CASUALTIES = (0.2, 0.5)
_WAR_WINNER_CASUALTIES = (0.05, 0.25)
_STALEMATE_CASUALTIES = (0.05, 0.2)


@dataclass(order=True)
class _Scheduled:
    time: float
    seq: int
    kind: Literal["act", "resolve"] = field(compare=False)
    people: str = field(compare=False, default="")
    war: frozenset[str] = field(compare=False, default=frozenset())
    war_started: float = field(compare=False, default=0.0)


@dataclass(frozen=True)
class SimResult:
    events: tuple[Event, ...]
    state: WorldState


def simulate(
    ctx: SimContext,
    homes: dict[str, int],
    *,
    rng: random.Random,
    start: float,
    end: float,
) -> SimResult:
    """Found every people in ``homes`` at ``start`` and run history until ``end``.

    ``homes`` maps each people id to its (distinct, in-range) homeland region id.
    """
    if end < start:
        msg = "end must not be before start"
        raise ValueError(msg)
    n_regions = len(ctx.regions.regions)
    for pid, region in homes.items():
        if pid not in ctx.peoples:
            msg = f"unknown people {pid!r}"
            raise ValueError(msg)
        if not 0 <= region < n_regions:
            msg = f"{pid}: homeland region {region} does not exist (map has {n_regions})"
            raise ValueError(msg)
    if len(set(homes.values())) != len(homes):
        msg = "two peoples share a homeland region"
        raise ValueError(msg)
    return _Engine(ctx, rng, start, end).run(homes)


class _Engine:
    def __init__(self, ctx: SimContext, rng: random.Random, start: float, end: float) -> None:
        self.ctx = ctx
        self.rng = rng
        self.end = end
        self.state = WorldState(ctx, start)
        self.events: list[Event] = []
        self.queue: list[_Scheduled] = []
        self.seq = 0

    # ---- driver ------------------------------------------------------------------------

    def run(self, homes: dict[str, int]) -> SimResult:
        start = self.state.now
        for pid in sorted(homes):
            self._found(pid, homes[pid], start)
        for pid in self.state.living():
            self._schedule_action(pid, start)
        while self.queue:
            item = heapq.heappop(self.queue)
            if item.time > self.end:
                break
            if item.kind == "act":
                self._act(item.people, item.time)
            else:
                self._resolve(item)
        return SimResult(tuple(self.events), self.state)

    def _push(
        self,
        time: float,
        kind: Literal["act", "resolve"],
        *,
        people: str = "",
        war: frozenset[str] = frozenset(),
        war_started: float = 0.0,
    ) -> None:
        self.seq += 1
        item = _Scheduled(time, self.seq, kind, people, war, war_started)
        heapq.heappush(self.queue, item)

    def _emit(
        self,
        time: float,
        kind: EventKind,
        actors: tuple[str, ...],
        text: str,
        *,
        region: int | None = None,
        payload: dict[str, JsonValue] | None = None,
    ) -> None:
        event = Event(
            id=f"e{len(self.events) + 1:06d}",
            time=time,
            kind=kind,
            actors=actors,
            region=region,
            text=text,
            payload=payload or {},
        )
        self.state.apply(event)
        self.events.append(event)

    # ---- founding and scheduling -------------------------------------------------------

    def _found(self, pid: str, region: int, time: float) -> None:
        params = self.ctx.params
        population = min(
            MAX_POPULATION,
            max(
                params.founding_fraction * self.ctx.capacity[region],
                2.0 * params.min_viable_population,
            ),
        )
        self._emit(
            time,
            EventKind.FOUNDING,
            (pid,),
            f"The {_p(pid)} are established in {_r(region)}.",
            region=region,
            payload={"population": population},
        )

    def _schedule_action(self, pid: str, now: float) -> None:
        people = self.ctx.peoples[pid]
        pace = _MIN_ACTION_RATE + 0.5 * (people.expansionism + people.aggression)
        wait = self.rng.expovariate(pace / self.ctx.params.action_interval)
        self._push(now + wait, "act", people=pid)

    # ---- decisions ---------------------------------------------------------------------

    def _act(self, pid: str, time: float) -> None:
        if not self.state.is_alive(pid) or self._dies_out(pid, time):
            return
        self._schedule_action(pid, time)
        if self.state.at_war(pid):
            return
        params = self.ctx.params
        people = self.ctx.peoples[pid]
        capacity = self.state.capacity_of(pid)
        pressure = self.state.population_at(pid, time) / capacity
        crowded = pressure >= params.expansion_threshold
        free = self._free_neighbors(pid)

        if free and crowded and self.rng.random() < 0.2 + 0.7 * people.expansionism:
            region = self.rng.choices(free, weights=[self.ctx.capacity[r] for r in free])[0]
            self._emit(
                time,
                EventKind.EXPANSION,
                (pid,),
                f"The {_p(pid)} settle {_r(region)}.",
                region=region,
            )
            return

        if crowded and not free and self._try_sea_settlement(pid, time):
            return

        war_odds = (
            params.war_chance * people.aggression * (1.0 - _DIPLOMACY_DAMPING * people.diplomacy)
        )
        if (crowded or not free) and self.rng.random() < war_odds:
            self._maybe_declare_war(pid, time)

    def _try_sea_settlement(self, pid: str, time: float) -> bool:
        """A crowded people with no free land may sail to an unclaimed coast across the water."""
        targets: dict[int, int] = {}  # target region -> owned region the boats leave from
        for origin in sorted(self.state.regions_of.get(pid, ())):
            for target in sorted(self.ctx.sea[origin]):
                if self.state.owner[target] is None:
                    targets.setdefault(target, origin)
        if not targets:
            return False
        people = self.ctx.peoples[pid]
        chance = self.ctx.params.sea_settlement_chance * (
            _SEA_SETTLER_BASE + (1.0 - _SEA_SETTLER_BASE) * people.expansionism
        )
        if self.rng.random() >= chance:
            return False
        options = sorted(targets)
        target = self.rng.choices(options, weights=[self.ctx.capacity[r] for r in options])[0]
        origin = targets[target]
        self._emit(
            time,
            EventKind.EXPANSION,
            (pid,),
            f"The {_p(pid)} sail from {_r(origin)} and settle {_r(target)}.",
            region=target,
            payload={"by_sea": True, "from_region": origin},
        )
        return True

    def _free_neighbors(self, pid: str) -> list[int]:
        neighbors = self.ctx.regions.neighbors
        found = {
            n
            for r in self.state.regions_of.get(pid, ())
            for n in neighbors[r]
            if self.state.owner[n] is None
        }
        return sorted(found)

    def _rival_peoples(self, pid: str, time: float) -> dict[str, bool]:
        """Peoples ``pid`` could attack now, mapped to whether contact is by sea only."""
        truce = self.ctx.params.truce_years
        by_land: set[str] = set()
        by_sea: set[str] = set()
        for r in self.state.regions_of.get(pid, ()):
            for contacts, found in (
                (self.ctx.regions.neighbors[r], by_land),
                (self.ctx.sea[r], by_sea),
            ):
                for n in contacts:
                    other = self.state.owner[n]
                    if other is None or other == pid or self.state.at_war(other):
                        continue
                    last = self.state.last_war_end.get(pair_key(pid, other))
                    if last is None or time - last >= truce:
                        found.add(other)
        return {other: other not in by_land for other in sorted(by_land | by_sea)}

    def _maybe_declare_war(self, pid: str, time: float) -> None:
        rivals = self._rival_peoples(pid, time)
        if not rivals:
            return
        mine = self._strength(pid, time, defending=False)
        candidates = list(rivals)
        weights: list[float] = []
        for rival in candidates:
            odds = mine / self._strength(rival, time, defending=True)
            weight = min(_MAX_STRENGTH_ODDS, max(1.0 / _MAX_STRENGTH_ODDS, odds))
            weights.append(weight * (_SEA_WAR_WEIGHT if rivals[rival] else 1.0))
        target = self.rng.choices(candidates, weights=weights)[0]
        naval = rivals[target]
        how = " across the sea" if naval else ""
        self._emit(
            time,
            EventKind.WAR_DECLARED,
            (pid, target),
            f"The {_p(pid)} declare war on the {_p(target)}{how}.",
            payload={"by_sea": True} if naval else None,
        )
        duration = max(1.0, self.rng.expovariate(1.0 / self.ctx.params.war_duration))
        self._push(time + duration, "resolve", war=pair_key(pid, target), war_started=time)

    def _strength(self, pid: str, time: float, *, defending: bool) -> float:
        people: People = self.ctx.peoples[pid]
        base = self.state.population_at(pid, time) * (0.6 + 0.8 * people.aggression)
        bonus = self.ctx.params.defender_bonus if defending else 1.0
        return max(base * bonus, 1e-9)

    # ---- war resolution ----------------------------------------------------------------

    def _resolve(self, item: _Scheduled) -> None:
        war = self.state.wars.get(item.war)
        if war is None or war.started != item.war_started:
            return  # a combatant died out mid-war, so the war already ended with it
        time = item.time
        a, d = war.aggressor, war.defender
        strength_a = self._strength(a, time, defending=False)
        strength_d = self._strength(d, time, defending=True)
        p_attacker = strength_a**2 / (strength_a**2 + strength_d**2)

        winner: str | None = None
        loser: str | None = None
        taken: list[int] = []
        if self.rng.random() < self.ctx.params.stalemate_chance:
            outcome = "stalemate"
            casualties = {
                a: self.rng.uniform(*_STALEMATE_CASUALTIES),
                d: self.rng.uniform(*_STALEMATE_CASUALTIES),
            }
            text = f"The war between the {_p(a)} and the {_p(d)} ends in a stalemate."
        else:
            attacker_wins = self.rng.random() < p_attacker
            outcome = "attacker_victory" if attacker_wins else "defender_victory"
            winner, loser = (a, d) if attacker_wins else (d, a)
            p_win = p_attacker if attacker_wins else 1.0 - p_attacker
            taken = self._take_regions(winner, loser, p_win)
            casualties = {
                loser: self.rng.uniform(*_WAR_LOSER_CASUALTIES),
                winner: self.rng.uniform(*_WAR_WINNER_CASUALTIES),
            }
            land = _taking(taken)
            text = f"The {_p(winner)} defeat the {_p(loser)}{land}."
        self._emit(
            time,
            EventKind.WAR_ENDED,
            (a, d),
            text,
            payload={
                "outcome": outcome,
                "winner": winner,
                "loser": loser,
                "regions_taken": list(taken),
                "casualties": dict(casualties),
            },
        )
        for pid in (a, d):
            if self.state.is_alive(pid):
                self._dies_out(pid, time)

    def _take_regions(self, winner: str, loser: str, p_win: float) -> list[int]:
        """Regions the victor seizes, preferring those bordering its own land.

        The share grows with how decisive the win was (``p_win``, the same odds that decided
        it): an upset win takes little, a rout takes more. The loser keeps at least one
        region unless the rout was overwhelming.
        """
        owned = sorted(self.state.regions_of.get(loser, ()))
        fraction = min(0.7, max(0.1, 0.8 * p_win - 0.2))
        count = max(1, math.ceil(fraction * len(owned)))
        if p_win < _OVERWHELMING:
            count = min(count, len(owned) - 1)
        neighbors = self.ctx.reach  # land borders and sea links both count as 'bordering'
        held = set(self.state.regions_of.get(winner, ()))
        remaining = set(owned)
        border = [r for r in owned if neighbors[r] & held]
        queued = set(border)
        taken: list[int] = []
        while len(taken) < count:
            if border:
                i = self.rng.randrange(len(border))
                border[i], border[-1] = border[-1], border[i]
                pick = border.pop()
            else:  # the loser's remaining land touches nothing the winner holds
                pick = self.rng.choice(sorted(remaining))
            queued.discard(pick)
            remaining.discard(pick)
            taken.append(pick)
            for n in sorted(neighbors[pick]):
                if n in remaining and n not in queued:
                    queued.add(n)
                    border.append(n)
        return taken

    def _dies_out(self, pid: str, time: float) -> bool:
        """Emit an extinction if ``pid`` can no longer sustain a viable population."""
        if self.state.population_at(pid, time) >= self.ctx.params.min_viable_population:
            return False
        self._emit(time, EventKind.EXTINCTION, (pid,), f"The {_p(pid)} pass out of history.")
        return True
