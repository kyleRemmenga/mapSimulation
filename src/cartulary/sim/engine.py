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

A war still open at ``end`` leaves a ``war_declared`` event with no matching ``war_ended``. A civil
war is the exception: it opens with a ``split`` event (``cause="civil_war"``), not a
``war_declared``, and is ended by the ordinary ``war_ended``.
Engine event ids are ``e000001``, ``e000002``, ... in emission order.
"""

import colorsys
import hashlib
import heapq
import math
import random
import re
import time
from collections.abc import Iterable, Iterator, Sequence
from dataclasses import dataclass, field, replace
from itertools import chain
from typing import Literal, TypedDict

from pydantic import JsonValue, TypeAdapter

from cartulary import lore
from cartulary.history import homelands
from cartulary.mapgrid import Terrain
from cartulary.model import (
    MAX_ACTORS,
    TRAIT_FIELDS,
    Event,
    EventKind,
    People,
    SimParams,
    children_of,
    people_payload,
)
from cartulary.project import SimulationTooLargeError
from cartulary.regions import RegionGraph, centroid_distance_sq
from cartulary.sim.setup import make_name
from cartulary.sim.state import (
    MAX_POPULATION,
    MAX_TOTAL_PEOPLES,
    SCAR_RICH_VALUE,
    TRADE_ROUTE_CAP,
    InvalidEventError,
    Place,
    SimContext,
    WorldState,
    pair_key,
)


def _lore_id(prefix: str, name: str, taken: set[str]) -> str:
    """An id for a culture or faith named ``name``, taken from a hash of the name.

    Deriving the id from the name (not from a counter) means a re-simulation that regenerates a
    discarded culture or faith under a different name never hands its old id to a different one:
    a pinned event that still refers to the old id then fails visibly (a warning) instead of
    quietly landing in the wrong culture or faith. The id is made unique among ``taken``.
    """
    digest = hashlib.sha256(name.encode()).hexdigest()[:8]
    ident, n = f"{prefix}-{digest}", 1
    while ident in taken:
        n += 1
        ident = f"{prefix}-{digest}-{n}"
    taken.add(ident)
    return ident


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
# Relative likelihood of each kind of disaster by the terrain at its epicentre.
_DISASTER_WEIGHTS: dict[Terrain, dict[str, float]] = {
    Terrain.PLAINS: {"flood": 3.0, "drought": 3.0, "wildfire": 1.0, "earthquake": 0.5},
    Terrain.FOREST: {"wildfire": 4.0, "flood": 1.0, "drought": 0.5, "earthquake": 0.5},
    Terrain.MOUNTAIN: {"earthquake": 3.0, "volcano": 2.0, "blizzard": 3.0},
    Terrain.DESERT: {"drought": 4.0, "earthquake": 0.5, "wildfire": 0.5},
    Terrain.SNOW: {"blizzard": 4.0, "earthquake": 0.5},
    Terrain.WATER: {"flood": 1.0},  # regions are land-only; keeps the table total
}
_COASTAL_FLOOD_BOOST = 2.0
# Share of all regions a worst-case (severity 1) disaster can reach, so a blast scales with the map.
_REACH_SHARE = 0.12
_METEOR_REACH_SHARE = 0.30
_METEOR_RUIN_SHARE = 0.6  # of the regions a meteor hits
# Scars (SimParams.scar_effect scales both chances): of the regions a meteor ruins, the share that
# become a crater lake; of the other regions it hits, the share left with rich ore.
_SCAR_LAKE_CHANCE = 0.25
_SCAR_RICH_CHANCE = 0.15
_PLAGUE_SHARE = 0.15  # of ordinary (non-cataclysm) disasters
_PLAGUE_SPREAD = 0.4  # chance a plague crosses to each neighbour, ally or trade partner
_NOTABLE_LOSS = (
    0.02  # disasters that cost every people less than this and ruin nothing go unrecorded
)
_RUIN_SEVERITY = 0.45  # at or above this the epicentre is made uninhabitable
_DISASTER_PHRASES = {
    "flood": "flood ravages",
    "earthquake": "earthquake shakes",
    "volcano": "volcanic eruption devastates",
    "wildfire": "wildfire sweeps",
    "drought": "drought grips",
    "blizzard": "blizzard buries",
    "plague": "plague breaks out in",
}
MAX_STEPS = 500_000  # scheduled occurrences one run may process (a typical 1,000-year world: ~4k)
DEFAULT_TIME_BUDGET = 30.0  # seconds one run may take before it is refused
_MAX_ALLIES = 3  # no people holds more alliances than this, which keeps blocs from swallowing all
_SEA_SETTLER_BASE = (
    0.3  # even a landlocked-minded (seafaring 0) people sails at this share of the chance
)
# Trait scales: a middling people (every trait 0.5) behaves like the old three-trait average.
_MAX_FRONTS = 3  # wars one people fights at once, when SimParams.front_strain is on
_WAR_SCALE = 0.5  # belligerence -> share of SimParams.war_chance
_BETRAYAL_SCALE = 0.5  # (1 - honor) -> share of SimParams.betrayal_chance
# Lore constants (rulers and commanders); they shape the story only, never a decision.
_REIGN = (20.0, 60.0)  # years a ruler reigns
_USURPATION = 0.25  # chance a succession is a usurpation, times (1 - honor)
_RULER_LEADS = 0.6  # chance a victorious people's ruler led its army in person
_DRIFT = 0.25  # chance a people born of a split drifts into a culture of its own
_DRIFT_CIVIL_WAR = 0.5  # the same for rebels, who break from the old ways more often
_SETTLEMENT = 0.12  # chance a newly settled region becomes a named settlement
_SACK = 0.25  # chance a conquered city or fortress is sacked and falls


class _Namesake(TypedDict, total=False):
    """``_new_place`` arguments for a place named for a gifted ruler (empty: not named)."""

    name: str
    deed: str
    namesake: str


_NAMESAKE = 0.5  # chance a key figure's new settlement is named for them
_MONUMENT = 0.05  # chance a new ruler raises a monument
_HOLY_SITE = 0.6  # chance a new faith has a holy site
_FAITH_AT_FOUNDING = 0.8  # chance a starting people follows a faith of its own (else it has none)
_HERESY = 0.6  # chance rebels in a civil war follow a heresy of their parent's faith
_HERESY_AT_BIRTH = 0.08  # the same for peoples that secede or break away peacefully
_FAITH_OF_FAITHLESS = 0.3  # chance a people born of a faithless parent founds a faith
_SPREAD = {"trade": 0.06, "alliance": 0.10, "conquest": 0.35}  # chance a faith is taken up
_REFORM = {"usurpation": 0.15, "heir": 0.03}  # chance a new ruler leads a schism, by how they rose
# Splitting (SimParams has the main knobs): fraction of a split's regions, who breaks away how.
_DRIFT_ISOLATION = 0.45  # a province cut off from the realm drifts into a culture of its own
_REGIONAL_DRIFT = 0.4  # chance scale (x isolation_effect x cut-off share) a cut-off piece drifts
_HERESY_ISOLATION = 0.25  # ...and follows a heresy of its parent's faith more often
# Plot armor (``People.favor``, 0..1): at full favour a people fights as if twice as strong, loses
# half as many people in wars and disasters, and settles free land 50% more readily. Each is
# exactly neutral at 0 and takes no extra draw.
_FIGURE_REASONS = ("heir", "usurpation")  # coronations that may raise a key figure
_REFORM_OF_FAITH = 0.5  # a reformer with a faith reforms it this often (else the culture)
_FAVOR_STRENGTH = 1.0
_FAVOR_SHELTER = 0.5
_FAVOR_GROWTH = 0.5
_SEA_BARRIER = 0.5  # how hard a sea crossing counts as when weighing alliance and trade partners
_ISOLATION_BARRIER = 0.5  # a border at least this hard (mountains, a river) cuts a realm in two
_MIN_SPLIT_REGIONS = 3  # a people needs at least this many regions to fracture
_SECESSION_SHARE = (0.15, 0.30)  # of its regions a seceding province takes
_COLLAPSE_ODDS = 0.35  # chance an over-large realm shatters instead of losing one province
_CIVIL_WAR_BASE = 0.25  # base chance a split is a civil war rather than a peaceful secession
_CIVIL_WAR_BELLIGERENCE = 0.5  # ...plus this times the parent's belligerence
_CHILD_TRAIT_DRIFT = 0.15  # spread of a new people's traits around its parent's
_OVERWHELMING = 0.99  # win probability above which a victor may annihilate a people's last land
_VASSAL_CALL = 0.85  # chance a vassal answers its suzerain's call to war (no honor roll)
_REVOLT_STRENGTH = (0.25, 3.0)  # a revolt grows with vassal/suzerain strength, within these bounds
_REVOLT_BUSY = 2.0  # ...and doubles while the suzerain is at war elsewhere
_WAR_LOSER_CASUALTIES = (0.2, 0.5)
_WAR_WINNER_CASUALTIES = (0.05, 0.25)
_STALEMATE_CASUALTIES = (0.05, 0.2)


@dataclass(order=True)
class _Scheduled:
    time: float
    seq: int
    kind: Literal[
        "act", "resolve", "lapse", "trade_lapse", "vassal_lapse", "disaster", "forced", "reign"
    ] = field(compare=False)
    people: str = field(compare=False, default="")
    war: frozenset[str] = field(compare=False, default=frozenset())
    war_started: float = field(compare=False, default=0.0)
    event: Event | None = field(compare=False, default=None)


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
    disaster_rng: random.Random | None = None,
    lore_rng: random.Random | None = None,
    fate_rng: random.Random | None = None,
    time_budget: float | None = DEFAULT_TIME_BUDGET,
) -> SimResult:
    """Found every people in ``homes`` at ``start`` and run history until ``end``.

    ``homes`` maps each people id to its (distinct, in-range) homeland region id. Disasters draw
    from their own stream (``disaster_rng``, by default seeded from ``rng``), so changing the
    disaster rate does not reshuffle wars, alliances and trade until a disaster changes the world.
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
    return _Engine(ctx, rng, start, end, disaster_rng, time_budget, lore_rng, fate_rng).run(homes)


class _Engine:
    def __init__(
        self,
        ctx: SimContext,
        rng: random.Random,
        start: float,
        end: float,
        disaster_rng: random.Random | None = None,
        time_budget: float | None = DEFAULT_TIME_BUDGET,
        lore_rng: random.Random | None = None,
        fate_rng: random.Random | None = None,
    ) -> None:
        self.time_budget = time_budget
        self.ctx = ctx
        self.rng = rng
        self.drng = disaster_rng or random.Random(rng.getrandbits(64))
        # Lore has two streams of its own, so it never shifts the simulation's own dice. ``lrng``
        # is pure flavour (names, epithets, causes, battles, commanders): nothing it draws is ever
        # read by a rule. ``frng`` holds the lore rolls that DO feed the rules, through the
        # modifiers on the odds: whether a people follows a faith, whether a split drifts, how a
        # faith spreads, when reigns end, and which places stand (settlements, holy sites,
        # monuments, sacks: with ``place_effect`` on, a place raises its region's capacity).
        # Keeping them apart means flavour (a pinned ruler's name, a reworded war) cannot cascade
        # into different wars. The defaults are fixed, not drawn
        # from ``rng``, for the same reason; real runs pass seeded streams (run.py, edit.py).
        self.lrng = lore_rng or random.Random("lore")
        self.frng = fate_rng or random.Random("fate")
        self.figure_names: dict[
            str, dict[str, int]
        ] = {}  # people -> ruler names used -> highest no.
        self.figure_ids: set[str] = set()  # ids of rulers already named (also those of a kept past)
        # culture ids and names already taken (also those of a kept past and of pinned events)
        self.culture_ids: set[str] = set()
        self.culture_names: set[str] = set()
        # (kind, people, time) of pinned succession/culture events: the engine leaves those
        # moments to the DM's event rather than also making its own
        self.pinned_lore: set[tuple[EventKind, str, float]] = set()
        self.place_ids: set[str] = set()  # place ids and names already taken
        self.place_names: set[str] = set()
        self.faith_ids: set[str] = set()  # faith ids already taken
        self.faith_names: set[str] = set()
        self.war_names: set[str] = set()  # names taken so far (also those of a kept past)
        self.treaty_names: set[str] = set()  # likewise for the treaties that end wars
        self.past: tuple[Event, ...] = ()  # events before the cut when resuming (for war causes)
        self.end = end
        self.state = WorldState(ctx, start)
        self.events: list[Event] = []
        self.queue: list[_Scheduled] = []
        self.seq = 0
        self.steps = 0  # scheduled occurrences processed so far (bounded by MAX_STEPS)
        self.used_ids: set[str] = set()  # ids that must not be reused (when resuming a history)
        # Peoples that pinned split/collapse events still to come will bring into being: a
        # people born sooner must not take their names or ids.
        self.reserved_peoples: list[People] = []
        self.id_counter = 0
        # Pinned (forced) events still waiting to happen. The engine steers around them so it does
        # not pre-empt a fact the DM has fixed: it forms no rival alliance/route/war for a pair
        # with one pending, and does not extinguish a people whose extinction is pending.
        self.pending: dict[str, set[frozenset[str]]] = {
            "alliance": set(),
            "trade": set(),
            "war": set(),
            "extinct": set(),
            "war_end": set(),
            "alliance_end": set(),
            "trade_end": set(),
            "vassal": set(),
            "vassal_end": set(),
        }

    def _next_id(self) -> str:
        while True:
            self.id_counter += 1
            candidate = f"e{self.id_counter:06d}"
            if candidate not in self.used_ids:
                return candidate

    # ---- driver ------------------------------------------------------------------------

    def run(self, homes: dict[str, int]) -> SimResult:
        start = self.state.now
        for pid in sorted(homes):
            self._found(pid, homes[pid], start)
        for pid in self.state.living():
            self._schedule_action(pid, start)
        self._schedule_disaster(start)
        self._loop()
        return SimResult(tuple(self.events), self.state)

    def resume(
        self,
        state: WorldState,
        *,
        from_time: float,
        reserved_ids: set[str],
        forced: Sequence[Event],
        past: Sequence[Event] = (),
    ) -> SimResult:
        """Continue a history from ``state`` at ``from_time`` (new events only are returned).

        ``forced`` events are DM-pinned facts: each is applied at its own time, ahead of anything
        the engine generates then. One that can no longer happen is not applied; a warning note
        carrying the original event takes its place. Everything else is generated afresh from
        ``state``: peoples' decisions, ongoing wars' endings, treaty and route lapses, disasters.
        ``past`` is the history before the cut: it is read (never changed) so new wars take
        names and causes that agree with it.
        """
        self.state = state
        self.past = tuple(past)
        for event in self.past:
            self._take_lore(event)
        self.used_ids = set(reserved_ids)
        self.id_counter = max(
            (int(i[1:]) for i in reserved_ids if re.fullmatch(r"e\d+", i)), default=0
        )
        for event in forced:  # first, so they win ties on time
            self._push(event.time, "forced", event=event)
            self._reserve(event, add=True)
            self.reserved_peoples.extend(children_of(event))
            self._take_lore(event)
            lore_kinds = (EventKind.CULTURE, EventKind.SUCCESSION, EventKind.FAITH)
            # (a pinned capital stands in for the engine's own at that moment)
            capital = event.kind == EventKind.PLACE and lore.place_kind(event) == "capital"
            regional = event.kind == EventKind.CULTURE and event.region is not None
            if (event.kind in lore_kinds or capital) and event.actors and not regional:
                self.pinned_lore.add((event.kind, event.actors[0], event.time))
        for pid in state.living():
            self._schedule_action(pid, from_time)
        # (a regenerated ending is not scheduled where a pinned one is waiting: it could fire first)
        for key in sorted(state.wars, key=sorted):
            if key not in self.pending["war_end"]:
                duration = max(1.0, self.rng.expovariate(1.0 / self.ctx.params.war_duration))
                self._push(
                    from_time + duration, "resolve", war=key, war_started=state.wars[key].started
                )
        for key in sorted(state.alliances, key=sorted):
            if key not in self.pending["alliance_end"]:
                span = max(1.0, self.rng.expovariate(1.0 / self.ctx.params.alliance_duration))
                self._push(from_time + span, "lapse", war=key, war_started=state.alliances[key])
        for key in sorted(state.trade, key=sorted):
            if key not in self.pending["trade_end"]:
                span = max(1.0, self.rng.expovariate(1.0 / self.ctx.params.trade_duration))
                self._push(from_time + span, "trade_lapse", war=key, war_started=state.trade[key])
        for vassal in sorted(state.vassals):
            suzerain, since = state.vassals[vassal]
            if pair_key(suzerain, vassal) not in self.pending["vassal_end"]:
                self._schedule_vassal_lapse(suzerain, vassal, since, from_time)
        for pid in sorted(state.living()):  # (a project from before cultures, or a DM-added people)
            if pid not in state.culture_of:
                self._new_culture(pid, from_time, "founding")
        homes = homelands(self.past)
        for pid in sorted(state.living()):  # (a project from before places, or a DM-added people)
            owned = sorted(state.regions_of.get(pid, ()))
            founded_any = any(p.founder == pid for p in state.places.values())
            held = any(p.kind in lore.SETTLEMENT_KINDS for r in owned for p in state.standing_in(r))
            if owned and not founded_any and not held:
                home = homes.get(pid)
                self._new_place(pid, home if home in owned else owned[0], from_time, "capital")
        if not state.faiths:  # a history from before faiths: give its peoples the chance of one
            for pid in sorted(state.living()):
                self._maybe_found_faith(pid, from_time)
        sitting = {pid: state.rulers[pid] for pid in sorted(state.rulers)}
        for pid in sorted(state.living()):  # (a project from before rulers, or a DM-added people)
            if pid not in sitting:
                self._crown(pid, from_time, "heir")  # (it schedules its own reign)
        for pid, ruler in sitting.items():  # sitting rulers' reigns end some time after the cut
            end = max(
                ruler.since + self.frng.uniform(*_REIGN), from_time + self.frng.uniform(1.0, 10.0)
            )
            self._push(end, "reign", people=pid, war_started=ruler.since)
        self._schedule_disaster(from_time)
        self._loop()
        return SimResult(tuple(self.events), self.state)

    def _loop(self) -> None:
        deadline = None if self.time_budget is None else time.monotonic() + self.time_budget
        while self.queue:
            self.steps += 1
            if deadline is not None and self.steps % 256 == 0 and time.monotonic() > deadline:
                msg = (
                    f"this simulation took longer than {self.time_budget:g} seconds; shorten the "
                    "period or use fewer peoples"
                )
                raise SimulationTooLargeError(msg)
            if self.steps > MAX_STEPS:
                msg = (
                    f"this simulation needs more than {MAX_STEPS:,} steps; shorten the period, "
                    "use fewer peoples, or raise the interval between decisions"
                )
                raise SimulationTooLargeError(msg)
            item = heapq.heappop(self.queue)
            if item.time > self.end:
                heapq.heappush(self.queue, item)  # keep it: a pinned event out here gets a warning
                break
            if item.kind == "act":
                self._act(item.people, item.time)
            elif item.kind == "lapse":
                self._lapse(item)
            elif item.kind == "trade_lapse":
                self._trade_lapse(item)
            elif item.kind == "vassal_lapse":
                self._vassal_lapse(item)
            elif item.kind == "disaster":
                self._natural_disaster(item.time)
            elif item.kind == "reign":
                self._reign(item)
            elif item.kind == "forced":
                assert item.event is not None  # noqa: S101
                self._apply_forced(item.event)
            else:
                self._resolve(item)
        for item in sorted(self.queue):  # pinned events beyond the end of the simulated span
            if item.kind == "forced" and item.event is not None:
                self._skip_forced(item.event, "it falls after the end of the simulated period")

    # ---- pinned (forced) events ---------------------------------------------------------

    def _reserve(self, event: Event, *, add: bool) -> None:
        key = frozenset(event.actors)
        bucket: set[frozenset[str]] | None = None
        if event.kind == EventKind.ALLIANCE:
            bucket = self.pending["alliance"]
        elif event.kind == EventKind.TRADE and event.payload.get("action") == "open":
            bucket = self.pending["trade"]
        elif event.kind == EventKind.WAR_DECLARED:
            bucket = self.pending["war"]
        elif event.kind == EventKind.EXTINCTION:
            bucket = self.pending["extinct"]
        elif event.kind == EventKind.WAR_ENDED:
            bucket = self.pending["war_end"]
        elif event.kind == EventKind.TREATY_BROKEN:
            bucket = self.pending["alliance_end"]
        elif event.kind == EventKind.TRADE and event.payload.get("action") == "close":
            bucket = self.pending["trade_end"]
        elif event.kind == EventKind.VASSAL:
            bucket = self.pending[
                "vassal" if event.payload.get("action") == "submit" else "vassal_end"
            ]
        if bucket is not None:
            (bucket.add if add else bucket.discard)(key)

    def _voice_for(self, pid: str) -> list[str]:
        """What a people's names sound like: its culture's lineage, else its own id."""
        culture = self.state.culture_of.get(pid)
        return self.state.lineage(culture) if culture else [pid]

    def _next_culture_id(self, name: str) -> str:
        return _lore_id("cul", name, self.culture_ids)

    def _new_culture(
        self,
        pid: str,
        time: float,
        reason: str,
        parent: str | None = None,
        *,
        deed: str | None = None,
    ) -> None:
        """``pid`` founds a culture (or drifts from ``parent``'s). Lore: only the lore stream.

        ``deed`` is the id of the key figure whose reform this is (recorded in the payload).
        """
        if not self.state.is_alive(pid) or (EventKind.CULTURE, pid, time) in self.pinned_lore:
            return
        if parent is not None and parent in self.state.cultures:
            before = self.state.cultures[parent]
            name = lore.drift_name(self.lrng, before.name, self.culture_names)
            customs = lore.customs_for(self.lrng, before.customs)
        else:
            before, parent = None, None
            name = lore.culture_name(self.lrng, self.culture_names)
            customs = lore.customs_for(self.lrng)
        culture: dict[str, JsonValue] = {
            "id": self._next_culture_id(name),
            "name": name,
            "customs": list(customs),
        }
        if parent is not None:
            culture["parent"] = parent
        if reason == "reform":
            text = (
                f"A reformer remakes the ways of the {_p(pid)}: they become the {name}, "
                f"who keep {customs[0]}."
            )
        elif before is None:
            text = f"The {_p(pid)} hold to the {name} way of life, known for {customs[0]}."
        else:
            text = (
                f"Cut off from the {before.name} ways, the {_p(pid)} grow into a culture of their "
                f"own: the {name}, who keep {customs[0]}."
            )
        payload: dict[str, JsonValue] = {"culture": culture, "reason": reason}
        if deed is not None:
            payload["deed"] = deed
        self._emit(time, EventKind.CULTURE, (pid,), text, payload=payload)

    def _join_culture(self, pid: str, time: float, culture_id: str, reason: str) -> None:
        culture = self.state.cultures.get(culture_id)
        if (
            culture is None
            or not self.state.is_alive(pid)
            or (EventKind.CULTURE, pid, time) in self.pinned_lore
        ):
            return
        self._emit(
            time,
            EventKind.CULTURE,
            (pid,),
            f"The {_p(pid)} keep the {culture.name} ways.",
            payload={"culture": {"id": culture_id}, "reason": reason},
        )

    def _inherit_culture(
        self,
        child: str,
        inherited: str | None,
        time: float,
        *,
        civil_war: bool,
        isolated: bool = False,
    ) -> None:
        """A people born of a split takes its parent's culture, or drifts from it (lore stream).

        ``inherited`` is the parent's culture as it stood *before* the split: a collapse that
        leaves the parent with no land ends it, and with it the parent's culture.
        """
        if inherited is None:
            self._new_culture(child, time, "founding")
        elif self.frng.random() < (
            _DRIFT_CIVIL_WAR if civil_war else _DRIFT_ISOLATION if isolated else _DRIFT
        ):
            self._new_culture(child, time, "drift", parent=inherited)
        else:
            self._join_culture(child, time, inherited, "birth")

    def _new_place(
        self,
        pid: str,
        region: int,
        time: float,
        kind: str,
        *,
        name: str | None = None,
        moved_from: Place | None = None,
        deed: str | None = None,
        namesake: str | None = None,
    ) -> None:
        """``pid`` founds a named place of ``kind`` in ``region`` (lore stream only).

        ``moved_from`` is the capital being replaced: the new one is its seat moved, not a founding.
        ``namesake`` is the title of the ruler the place is named for (the name is given too).
        """
        if (
            not self.state.is_alive(pid)
            or len(self.state.places_in(region)) >= lore.MAX_PLACES_PER_REGION
            or (kind == "capital" and (EventKind.PLACE, pid, time) in self.pinned_lore)
        ):
            return
        if name is None:
            chosen = lore.place_name(self.lrng, self._voice_for(pid), kind, self.place_names)
        else:  # (a fixed name, such as a battle's: a repeat gets an ordinal)
            chosen = lore.unique_name(name, self.place_names)
        place: dict[str, JsonValue] = {
            "id": _lore_id("plc", f"{chosen}:{region}", self.place_ids),
            "name": chosen,
            "kind": kind,
        }
        what = {
            "capital": f"raise {chosen}, their capital,",
            "city": f"found the city of {chosen}",
            "port": f"found the port of {chosen}",
            "fortress": f"build the fortress of {chosen}",
            "holy_site": f"hallow {chosen}",
            "monument": f"raise the {chosen}",
            "battlefield": f"remember {chosen}",
        }[kind]
        text = (
            f"{chosen} is remembered in {_r(region)}."
            if kind == "battlefield"
            else f"The {_p(pid)} {what} in {_r(region)}."
        )
        payload: dict[str, JsonValue] = {"action": "found", "place": place}
        if deed is not None:
            payload["deed"] = deed
        if moved_from is not None:
            text = (
                f"With {moved_from.name} lost, the {_p(pid)} raise {chosen} in {_r(region)} "
                "as their new capital."
            )
            payload["reason"] = "relocation"
            payload["replaces"] = moved_from.id
        if namesake:
            text = f"{text.removesuffix('.')}, named for {namesake}."
        self._emit(time, EventKind.PLACE, (pid,), text, region=region, payload=payload)

    def _seat_of_power(self, pid: str, time: float) -> None:
        """A people born of a split that holds no settlement names a capital in its first region."""
        owned = sorted(self.state.regions_of.get(pid, ()))
        held = any(
            p.kind in lore.SETTLEMENT_KINDS for r in owned for p in self.state.standing_in(r)
        )
        if owned and not held:
            self._new_place(pid, owned[0], time, "capital")

    def _reseat(self, pid: str, time: float) -> None:
        """A people that lost its capital (conquered, sacked or destroyed) raises a new one.

        Only a people that once had a capital moves it, and only into land it still holds that
        is not in ruins: the richest such region, preferring one away from the old seat (ties to the
        lowest id), so no draw is taken.
        """
        if not self.state.is_alive(pid):
            return
        owned = sorted(self.state.regions_of.get(pid, ()))
        mine = [p for p in self.state.places.values() if p.founder == pid and p.kind == "capital"]
        if not owned or not mine:
            return
        held = set(owned)
        if any(p.fell is None and p.region in held for p in mine):
            return  # the seat is still theirs
        old = max(mine, key=lambda p: (p.founded, p.id))
        sites = [
            r
            for r in owned
            if not self.state.is_ruined(r, time)
            and len(self.state.places_in(r)) < lore.MAX_PLACES_PER_REGION
        ]
        if sites:  # (not among its own ruins if there is anywhere else)
            seat = max(sites, key=lambda r: (r != old.region, self.state.region_capacity(r), -r))
            self._new_place(
                pid, seat, time, "capital", moved_from=old, **self._namesake_for(pid, "capital")
            )

    def _fall(self, place: Place, time: float, cause: str) -> None:
        """A place falls to ruin: destroyed by a disaster, sacked in a war, or abandoned."""
        text = {
            "disaster": f"{place.name} is destroyed in {_r(place.region)}.",
            "war": f"{place.name} is sacked and left in ruins in {_r(place.region)}.",
            "abandonment": f"{place.name} is abandoned and falls to ruin in {_r(place.region)}.",
        }[cause]
        holder = self.state.owner[place.region]  # (whoever holds the land when it falls)
        self._emit(
            time,
            EventKind.PLACE,
            (holder,) if holder is not None else (),
            text,
            region=place.region,
            payload={"action": "fall", "place_id": place.id, "cause": cause},
        )

    def _maybe_settlement(self, pid: str, region: int, time: float, *, by_sea: bool) -> None:
        """A newly settled region may become a named settlement (every sea settlement does)."""
        if not by_sea and self.frng.random() >= _SETTLEMENT:
            return
        land = self.ctx.regions.regions[region]
        if by_sea or (land.coastal and self.ctx.sea[region]):
            kind = "port"
        elif land.dominant_terrain == Terrain.MOUNTAIN:
            kind = "fortress"
        else:
            kind = "city"
        self._new_place(pid, region, time, kind, **self._namesake_for(pid, kind))

    def _namesake_for(self, pid: str, kind: str) -> _Namesake:
        """``_new_place`` arguments naming a place for the gifted ruler of ``pid``, or none.

        One ``lrng`` roll while a key figure reigns (half the time they put their name on it),
        none otherwise, so no draw at ``figure_chance`` 0 and no decision ever changes.
        """
        ruler = self.state.rulers.get(pid)
        if ruler is None or ruler.gift is None or self.lrng.random() >= _NAMESAKE:
            return _Namesake()
        title = lore.figure_title({"name": ruler.name, "number": ruler.number})
        if not title:
            return _Namesake()
        name = lore.namesake_name(self.lrng, ruler.name, kind)
        return _Namesake(name=name, deed=ruler.id, namesake=title)

    def _ruin_places(self, regions: Iterable[int], time: float, cause: str) -> None:
        """Every settlement, holy site or monument in ``regions`` falls (a battlefield cannot)."""
        for region in sorted(set(regions)):
            for place in self.state.standing_in(region):
                if place.kind != "battlefield":
                    self._fall(place, time, cause)

    def _next_faith_id(self, name: str) -> str:
        return _lore_id("fai", name, self.faith_ids)

    def _new_faith(
        self,
        pid: str,
        time: float,
        via: str,
        parent: str | None = None,
        *,
        deed: str | None = None,
    ) -> None:
        """``pid`` founds a faith, or (with ``parent``) breaks from one. Lore stream only.

        ``deed`` is the id of the key figure whose deed this is (recorded in the payload).
        """
        if not self.state.is_alive(pid) or (EventKind.FAITH, pid, time) in self.pinned_lore:
            return
        before = self.state.faiths.get(parent) if parent is not None else None
        if before is not None:
            name = lore.schism_name(self.lrng, before.name, self.faith_names)
            tenets = lore.tenets_for(self.lrng, before.tenets)
        else:
            name = lore.faith_name(self.lrng, self.faith_names)
            tenets = lore.tenets_for(self.lrng)
        faith: dict[str, JsonValue] = {
            "id": self._next_faith_id(name),
            "name": name,
            "tenets": list(tenets),
        }
        if before is not None and parent is not None:
            faith["parent"] = parent
        if via == "prophecy" and before is None:
            text = (
                f"A prophet rises among the {_p(pid)} and proclaims {name}, "
                f"which holds that {tenets[0]}."
            )
        elif via == "prophecy" and before is not None:
            text = f"A prophet leads the {_p(pid)} out of {before.name} into {name}."
        elif before is None:
            text = f"The {_p(pid)} follow {name}, which holds that {tenets[0]}."
        elif via == "reform":
            text = f"A reforming ruler leads the {_p(pid)} out of {before.name} into {name}."
        else:
            text = f"A heresy takes hold among the {_p(pid)}: {name} breaks from {before.name}."
        action = "schism" if before is not None else "found"
        payload: dict[str, JsonValue] = {"action": action, "via": via, "faith": faith}
        if deed is not None:
            payload["deed"] = deed
        self._emit(time, EventKind.FAITH, (pid,), text, payload=payload)
        owned = sorted(self.state.regions_of.get(pid, ()))
        if owned and self.frng.random() < _HOLY_SITE:
            site = self.frng.choice(owned)
            # (a prophet or reformer's own deed hallows a site in their name half the time)
            named = self._namesake_for(pid, "holy_site") if deed is not None else _Namesake()
            self._new_place(pid, site, time, "holy_site", **named)

    def _adopt_faith(self, pid: str, time: float, faith_id: str, via: str) -> None:
        faith = self.state.faiths.get(faith_id)
        if (
            faith is None
            or not self.state.is_alive(pid)
            or self.state.faith_of.get(pid) == faith_id
            or (EventKind.FAITH, pid, time) in self.pinned_lore
        ):
            return
        text = {
            "birth": f"The {_p(pid)} keep {faith.name}, the faith of their forebears.",
            "trade": f"Through trade, the {_p(pid)} take up {faith.name}.",
            "alliance": f"Bound by alliance, the {_p(pid)} take up {faith.name}.",
            "conquest": f"Conquered, the {_p(pid)} are made to take up {faith.name}.",
        }.get(via, f"The {_p(pid)} take up {faith.name}.")
        self._emit(
            time,
            EventKind.FAITH,
            (pid,),
            text,
            payload={"action": "adopt", "via": via, "faith": {"id": faith_id}},
        )

    def _maybe_found_faith(self, pid: str, time: float) -> None:
        """A starting people may follow a faith of its own (and may not)."""
        if self.frng.random() < _FAITH_AT_FOUNDING:
            self._new_faith(pid, time, "founding")

    def _inherit_faith(
        self,
        child: str,
        inherited: str | None,
        time: float,
        *,
        civil_war: bool,
        isolated: bool = False,
    ) -> None:
        """A people born of a split follows its parent's faith, or a heresy of it (lore stream).

        ``inherited`` is the parent's faith as it stood before the split. Rebels in a civil war
        break from it far more often; a faithless parent may leave a child that finds a faith.
        """
        if inherited is None:
            if self.frng.random() < _FAITH_OF_FAITHLESS:
                self._new_faith(child, time, "founding")
        elif self.frng.random() < (
            _HERESY if civil_war else _HERESY_ISOLATION if isolated else _HERESY_AT_BIRTH
        ):
            self._new_faith(child, time, "heresy", parent=inherited)
        else:
            self._adopt_faith(child, time, inherited, "birth")

    def _spread_faith(self, giver: str, taker: str, time: float, via: str) -> None:
        """``taker`` may take up ``giver``'s faith (lore stream), replacing any it had."""
        faith = self.state.faith_of.get(giver)
        if faith is None or self.state.faith_of.get(taker) == faith:
            return
        if self.frng.random() < _SPREAD[via]:
            self._adopt_faith(taker, time, faith, via)

    def _exchange_faith(self, a: str, b: str, time: float, via: str) -> None:
        """Peoples who ally or trade may pass a faith between them (the larger gives more often)."""
        size_a, size_b = (self.state.population_at(p, time) for p in (a, b))
        giver, taker = (
            (a, b) if self.frng.random() < size_a / max(size_a + size_b, 1e-9) else (b, a)
        )
        if self.state.faith_of.get(giver) is None:
            giver, taker = taker, giver
        self._spread_faith(giver, taker, time, via)

    def _amity(self, a: str, b: str) -> float:
        """Factor by which the peoples' faiths raise (above 1) or lower the odds of an alliance
        or a trade route: up for a shared faith, down between a faith and its heresy.

        Unrelated faiths neither help nor hinder friendship (most pairs differ, so that would
        starve diplomacy); they only make a people likelier to be attacked (``_zeal``). Exactly
        1.0 when ``faith_effect`` is 0 or either people has no faith, so with the effect off
        every decision is as it was before faiths existed.
        """
        bond = self.state.bond(a, b)
        effect = self.ctx.params.faith_effect
        if bond > 0.0:
            return 1.0 + 2.0 * effect * bond
        if bond <= -1.0:
            return 1.0 / (1.0 + 2.0 * effect)
        return 1.0

    def _zeal(self, a: str, b: str) -> float:
        """Factor by which the peoples' faiths scale how likely ``a`` is to pick ``b`` as a war
        target: down for a shared faith, up for any rival faith (most for a heresy). Exactly 1.0
        when ``faith_effect`` is 0 or either people has no faith."""
        bond = self.state.bond(a, b)
        effect = self.ctx.params.faith_effect
        if bond > 0.0:
            return 1.0 / (1.0 + 2.0 * effect * bond)
        if bond < 0.0:
            return 1.0 + 2.0 * effect * -bond
        return 1.0

    def _crusade(self, pid: str) -> float:
        """Factor by which a rival creed next door raises ``pid``'s odds of going to war at all.

        1 + ``faith_effect`` x the strongest rivalry among the peoples it can reach (1 for a
        heresy, 0.5 for another creed; a shared faith or no faith adds nothing). Exactly 1.0
        when the effect is off or no neighbour is a rival, and it takes no draw.
        """
        effect = self.ctx.params.faith_effect
        if effect <= 0.0:
            return 1.0
        by_land, by_sea = self._contacts(pid)
        rivalry = max((-self.state.bond(pid, o) for o in sorted(by_land | by_sea)), default=0.0)
        return 1.0 + effect * max(0.0, rivalry)

    def _kin(self, a: str, b: str) -> float:
        """Factor (1 or more) by which kinship raises the odds of an alliance or a trade route.

        Exactly 1 when ``culture_affinity`` is 0 or the peoples are strangers, so a world with the
        effect off makes the very decisions it made before cultures existed.
        """
        return 1.0 + 2.0 * self.ctx.params.culture_affinity * self.state.kinship(a, b)

    def _crown(self, pid: str, time: float, reason: str) -> None:
        """A new ruler takes charge of ``pid`` (lore: draws only from the lore stream)."""
        if not self.state.is_alive(pid) or (EventKind.SUCCESSION, pid, time) in self.pinned_lore:
            return
        people = self.state.person(pid)
        name, number = lore.figure_name(
            self.lrng, self._voice_for(pid), self.figure_names.setdefault(pid, {})
        )
        figure: dict[str, JsonValue] = {
            "id": self._next_figure_id(),
            "name": name,
            "epithet": lore.epithet_for(self.lrng, people),
        }
        if number > 1:
            figure["number"] = number
        gift = self._roll_gift(reason)
        if gift is not None:  # a key figure: the fate stream decided it; only the words are lore
            figure["gift"], figure["renown"] = gift
            figure["epithet"] = lore.gift_epithet(self.lrng, gift[0])
        title = lore.figure_title(figure)
        before = self.state.rulers.get(pid)
        was = (
            lore.figure_title(
                {"name": before.name, "number": before.number, "epithet": before.epithet}
            )
            if before
            else ""
        )
        payload: dict[str, JsonValue] = {"figure": figure, "reason": reason}
        if before:
            payload["predecessor"] = before.id
        if gift is not None:
            text = f"{title}, {lore.GIFT_NOUNS[gift[0]]}, takes the rule of the {_p(pid)}."
        elif reason == "founding":
            text = f"{title} is the first ruler of the {_p(pid)}."
        elif reason == "secession":
            text = f"{title} leads the breakaway {_p(pid)}."
        elif reason == "usurpation" and was:
            text = f"{title} seizes the rule of the {_p(pid)} from {was}."
        elif was:
            text = f"{title} succeeds {was} as ruler of the {_p(pid)}."
        else:
            text = f"{title} takes the rule of the {_p(pid)}."
        self._emit(time, EventKind.SUCCESSION, (pid,), text, payload=payload)
        self._push(time + self.frng.uniform(*_REIGN), "reign", people=pid, war_started=time)
        if gift is not None:
            self._deeds(pid, time, str(figure["id"]), gift[0])

    def _roll_gift(self, reason: str) -> tuple[str, float] | None:
        """Whether a new ruler is a key figure, and with what gift and renown (fate stream).

        One roll per coronation of an heir or usurper, and none at all when ``figure_chance`` is 0.
        """
        chance = self.ctx.params.figure_chance
        if chance <= 0.0 or reason not in _FIGURE_REASONS or self.frng.random() >= chance:
            return None
        gift = self.frng.choice(lore.GIFTS)
        return gift, round(self.frng.uniform(*lore.RENOWN_RANGE), 2)

    def _gift_factor(self, pid: str, gift: str) -> float:
        """The lingering boost of ``pid``'s sitting ruler if they have ``gift`` (else exactly 1)."""
        effect = self.ctx.params.figure_effect
        ruler = self.state.rulers.get(pid)
        if effect <= 0.0 or ruler is None or ruler.gift != gift:
            return 1.0
        return 1.0 + effect * ruler.renown

    def _deeds(self, pid: str, time: float, figure: str, gift: str) -> None:
        """What a key figure does on taking power, by gift. Each deed that cannot happen is skipped.

        A conqueror forces a war on a rival, a prophet founds a faith (or breaks from the people's
        own), a reformer reforms the faith or else remakes the culture, a builder raises a
        monument. Every outcome goes in the event payload (``deed`` = the figure's id).
        """
        if not self.state.is_alive(pid):
            return
        if gift == "conqueror":
            if self.ctx.params.war_chance <= 0.0:
                return  # (a world with wars switched off has none, a conqueror's included)
            self._maybe_declare_war(pid, time, cause="key_figure", deed=figure)
        elif gift == "prophet":
            faith = self.state.faith_of.get(pid)
            self._new_faith(pid, time, "prophecy", parent=faith, deed=figure)
        elif gift == "reformer":
            faith = self.state.faith_of.get(pid)
            if faith is not None and self.frng.random() < _REFORM_OF_FAITH:
                self._new_faith(pid, time, "reform", parent=faith, deed=figure)
            else:
                culture = self.state.culture_of.get(pid)
                self._new_culture(pid, time, "reform", parent=culture, deed=figure)
        else:
            self._maybe_monument(pid, time, deed=figure)

    def _reign(self, item: _Scheduled) -> None:
        """A reign ends: an heir (or, among the dishonourable, a usurper) takes over."""
        ruler = self.state.rulers.get(item.people)
        if ruler is None or ruler.since != item.war_started:
            return  # the people died out, or a newer ruler (perhaps the DM's) replaced this one
        honor = self.state.person(item.people).honor
        usurped = self.frng.random() < _USURPATION * (1.0 - honor)
        reason = "usurpation" if usurped else "heir"
        self._crown(item.people, item.time, reason)
        sitting = self.state.rulers.get(item.people)
        if sitting is not None and sitting.gift is not None and sitting.since == item.time:
            return  # (a key figure's deeds stand in for the ordinary monument and reform rolls)
        self._maybe_monument(item.people, item.time)
        faith = self.state.faith_of.get(item.people)
        if faith is not None and self.frng.random() < _REFORM[reason]:
            self._new_faith(item.people, item.time, "reform", parent=faith)  # a reformer rises

    def _maybe_monument(self, pid: str, time: float, *, deed: str | None = None) -> None:
        """A new ruler may raise a monument in a region of their people, named for them.

        A builder (``deed``, the figure's id) always does, without the roll.
        """
        ruler = self.state.rulers.get(pid)
        owned = sorted(self.state.regions_of.get(pid, ()))
        if ruler is None or not owned or (deed is None and self.frng.random() >= _MONUMENT):
            return
        title = lore.figure_title({"name": ruler.name, "number": ruler.number})
        if title:  # (a ruler whose name cannot be read raises nothing)
            name = lore.monument_name(self.lrng, title)
            region = self.frng.choice(owned)
            self._new_place(pid, region, time, "monument", name=name, deed=deed)

    def _next_figure_id(self) -> str:
        n = len(self.figure_ids)
        while f"fig{n:05d}" in self.figure_ids:
            n += 1
        self.figure_ids.add(f"fig{n:05d}")
        return f"fig{n:05d}"

    def _commander(self, winner: str) -> dict[str, JsonValue]:
        """Who led the victor's army: its ruler, or else a general of its own (lore)."""
        ruler = self.state.rulers.get(winner)
        if ruler is not None and self.lrng.random() < _RULER_LEADS:
            title = lore.figure_title(
                {"name": ruler.name, "number": ruler.number, "epithet": ruler.epithet}
            )
            return {"name": title, "ruler": True, "figure": ruler.id}
        name, _ = lore.figure_name(self.lrng, self._voice_for(winner), {})
        epithet = lore.epithet_for(self.lrng, self.state.person(winner))
        return {"name": f"{name} {epithet}", "ruler": False}

    def _take_lore(self, event: Event) -> None:
        """Remember the names a lore-carrying event uses, so none is given out twice.

        A war-opening event's war name; a succession's figure id and name (with its number).
        """
        if event.kind == EventKind.PLACE:
            place = event.payload.get("place")
            if isinstance(place, dict):
                ident, name = place.get("id"), place.get("name")
                if isinstance(ident, str):
                    self.place_ids.add(ident)
                if isinstance(name, str):
                    self.place_names.add(name)
            return
        if event.kind == EventKind.FAITH:
            faith = event.payload.get("faith")
            if isinstance(faith, dict):
                ident, name = faith.get("id"), faith.get("name")
                if isinstance(ident, str):
                    self.faith_ids.add(ident)
                if isinstance(name, str):
                    self.faith_names.add(name)
            return
        if event.kind == EventKind.CULTURE:
            culture = event.payload.get("culture")
            if isinstance(culture, dict):
                ident, name = culture.get("id"), culture.get("name")
                if isinstance(ident, str):
                    self.culture_ids.add(ident)
                if isinstance(name, str):
                    self.culture_names.add(name)
            return
        if event.kind == EventKind.SUCCESSION:
            figure = event.payload.get("figure")
            if isinstance(figure, dict):
                ident, name, number = figure.get("id"), figure.get("name"), figure.get("number", 1)
                if isinstance(ident, str):
                    self.figure_ids.add(ident)
                if isinstance(name, str) and isinstance(number, int) and event.actors:
                    seen = self.figure_names.setdefault(event.actors[0], {})
                    seen[name] = max(seen.get(name, 0), number)
            return
        opens = (
            event.kind == EventKind.WAR_DECLARED and not event.payload.get("intervention")
        ) or (event.kind == EventKind.SPLIT and event.payload.get("cause") == "civil_war")
        name = lore.clean_name(event.payload.get("war_name"))
        if opens and name:
            self.war_names.add(name)
        treaty = lore.clean_name(event.payload.get("treaty"))
        if event.kind == EventKind.WAR_ENDED and treaty:
            self.treaty_names.add(treaty)

    def _recent(self) -> Iterator[Event]:
        """The history newest first: what this run produced, then what came before the cut."""
        return chain(reversed(self.events), reversed(self.past))

    def _apply_forced(self, event: Event) -> None:
        self._reserve(event, add=False)
        self._take_lore(event)
        if event.kind == EventKind.WAR_DECLARED:
            if not self._war_is_possible(event):
                return  # skipped into a warning, and nothing else was changed for its sake
            self._clear_the_way_for_war(event)
        births = event.kind in (EventKind.SPLIT, EventKind.COLLAPSE) and bool(event.actors)
        # (read before applying: a collapse can end the parent, and with it its culture and faith)
        inherited = self.state.culture_of.get(event.actors[0]) if births else None
        listed = event.payload.get("regions")
        if event.kind == EventKind.SPLIT and births and isinstance(listed, list):
            # (a split carries its province's regional culture, as the engine's own do)
            regions = [r for r in listed if isinstance(r, int) and not isinstance(r, bool)]
            inherited = self.state.regional_culture_of_all(regions) or inherited
        inherited_faith = self.state.faith_of.get(event.actors[0]) if births else None
        try:
            self.state.apply(event)
        except InvalidEventError as exc:
            self._skip_forced(event, str(exc))
            return
        self.events.append(event)
        self._after_forced(event, inherited, inherited_faith)

    def _war_is_possible(self, event: Event) -> bool:
        """Dry-run a pinned war (as if any treaty or route between the pair were already gone).

        Without this, a war that turns out to be impossible would still have cost the pair
        their alliance or trade route.
        """
        probe = self.state.copy()
        if len(event.actors) == 2:
            key = pair_key(*event.actors)
            probe.alliances.pop(key, None)
            probe.trade.pop(key, None)
            if probe.bound(*event.actors):
                for pid in event.actors:
                    probe.vassals.pop(pid, None)
        try:
            probe.apply(event)
        except InvalidEventError as exc:
            self._skip_forced(event, str(exc))
            return False
        return True

    def _clear_the_way_for_war(self, event: Event) -> None:
        """A pinned war between trading peoples or allies: close the route / break the treaty first.

        The engine does this itself before any war it declares; the companion events it generated
        were unpinned and so were regenerated away, and the pinned war should not suffer for that.
        """
        if len(event.actors) != 2:
            return
        a, b = event.actors
        if not (self.state.is_alive(a) and self.state.is_alive(b)):
            return
        key = pair_key(a, b)
        if key in self.state.trade:
            self._close_route(key, event.time, "war")
        if self.state.bound(a, b):
            vassal = a if self.state.suzerain_of(a) == b else b
            suzerain = b if vassal == a else a
            self._free_vassal(suzerain, vassal, event.time, "war")
        if key in self.state.alliances:
            self._emit(
                event.time,
                EventKind.TREATY_BROKEN,
                (a, b),
                f"The alliance between the {_p(a)} and the {_p(b)} ends as war breaks out.",
                payload={"reason": "war"},
            )

    def _after_forced(
        self, event: Event, inherited: str | None = None, inherited_faith: str | None = None
    ) -> None:
        """Do what the engine would have done right after generating this kind of event.

        ``inherited`` and ``inherited_faith`` are the parent's culture and faith before a forced
        split or collapse was applied.
        """
        time = event.time
        if event.kind == EventKind.FOUNDING:
            self._schedule_action(event.actors[0], time)
            self._new_culture(event.actors[0], time, "founding")
            self._maybe_found_faith(event.actors[0], time)
            if event.region is not None:
                self._new_place(event.actors[0], event.region, time, "capital")
            self._crown(event.actors[0], time, "founding")
        elif event.kind == EventKind.SUCCESSION:
            self._push(
                time + self.frng.uniform(*_REIGN), "reign", people=event.actors[0], war_started=time
            )
            ruler = self.state.rulers.get(event.actors[0])
            if (
                ruler is not None and ruler.gift is not None
            ):  # (an order is a fact: acts even at chance 0)
                self._deeds(event.actors[0], time, ruler.id, ruler.gift)  # (the DM's figure acts)
        elif event.kind == EventKind.WAR_DECLARED:
            duration = max(1.0, self.rng.expovariate(1.0 / self.ctx.params.war_duration))
            key = pair_key(*event.actors)
            if key not in self.pending["war_end"]:
                self._push(time + duration, "resolve", war=key, war_started=time)
            if not event.payload.get("intervention"):
                self._call_allies(event.actors[0], event.actors[1], time)
        elif event.kind == EventKind.ALLIANCE:
            span = max(1.0, self.rng.expovariate(1.0 / self.ctx.params.alliance_duration))
            if pair_key(*event.actors) not in self.pending["alliance_end"]:
                self._push(time + span, "lapse", war=pair_key(*event.actors), war_started=time)
        elif event.kind == EventKind.TRADE and event.payload.get("action") == "open":
            span = max(1.0, self.rng.expovariate(1.0 / self.ctx.params.trade_duration))
            if pair_key(*event.actors) not in self.pending["trade_end"]:
                self._push(
                    time + span, "trade_lapse", war=pair_key(*event.actors), war_started=time
                )
        elif event.kind == EventKind.VASSAL and event.payload.get("action") == "submit":
            suzerain, vassal = event.actors
            if pair_key(suzerain, vassal) not in self.pending["vassal_end"]:
                self._schedule_vassal_lapse(suzerain, vassal, time, time)
        elif event.kind in (EventKind.SPLIT, EventKind.COLLAPSE):
            for child in event.actors[1:]:
                self._schedule_action(child, time)
                self._inherit_culture(
                    child,
                    inherited,
                    time,
                    civil_war=event.kind == EventKind.SPLIT
                    and event.payload.get("cause") == "civil_war",
                    isolated=event.kind == EventKind.SPLIT
                    and event.payload.get("cause") == "isolation",
                )
                self._inherit_faith(
                    child,
                    inherited_faith,
                    time,
                    civil_war=event.kind == EventKind.SPLIT
                    and event.payload.get("cause") == "civil_war",
                    isolated=event.kind == EventKind.SPLIT
                    and event.payload.get("cause") == "isolation",
                )
                self._seat_of_power(child, time)
                self._crown(child, time, "secession")
            if event.kind == EventKind.SPLIT and event.payload.get("cause") == "civil_war":
                key = pair_key(event.actors[0], event.actors[1])
                if key not in self.pending["war_end"]:
                    self._schedule_war_end(key, time)
        elif event.kind in (EventKind.DISASTER, EventKind.WAR_ENDED):
            if event.kind == EventKind.DISASTER:
                # (as for a natural one: places in ruined land fall; a people that lost its
                # capital raises another)
                ruins = event.payload.get("ruins")
                if isinstance(ruins, dict):
                    self._ruin_places([int(r) for r in ruins if r.isdigit()], time, "disaster")
                for pid in event.actors:
                    self._reseat(pid, time)
            for pid in event.actors:
                if self.state.is_alive(pid):
                    self._dies_out(pid, time)

    def _end_anyway(self, event: Event) -> None:
        """A pinned ending that cannot happen must not leave its war/treaty/route open forever."""
        key = pair_key(*event.actors) if len(event.actors) == 2 else None
        if key is None:
            return
        time = event.time
        if event.kind == EventKind.WAR_ENDED and key in self.state.wars:
            wait = max(1.0, self.rng.expovariate(1.0 / self.ctx.params.war_duration))
            self._push(time + wait, "resolve", war=key, war_started=self.state.wars[key].started)
        elif event.kind == EventKind.TREATY_BROKEN and key in self.state.alliances:
            wait = max(1.0, self.rng.expovariate(1.0 / self.ctx.params.alliance_duration))
            self._push(time + wait, "lapse", war=key, war_started=self.state.alliances[key])
        elif (
            event.kind == EventKind.VASSAL
            and event.payload.get("action") == "release"
            and event.actors[1] in self.state.vassals
        ):
            suzerain, vassal = event.actors
            since = self.state.vassals[vassal][1]
            self._schedule_vassal_lapse(suzerain, vassal, since, time)
        elif (
            event.kind == EventKind.TRADE
            and event.payload.get("action") == "close"
            and key in self.state.trade
        ):
            wait = max(1.0, self.rng.expovariate(1.0 / self.ctx.params.trade_duration))
            self._push(time + wait, "trade_lapse", war=key, war_started=self.state.trade[key])

    def _skip_forced(self, event: Event, reason: str) -> None:
        """Replace an impossible pinned event with a visible warning that carries the original."""
        original = TypeAdapter(Event).dump_python(event, mode="json")
        payload: dict[str, JsonValue] = {
            "warning": "skipped_pinned_event",
            "reason": reason[:300],
            "skipped_event": original,
        }
        shown = event.text[:400]
        hint = ""
        if any(not self.state.knows(a) for a in event.actors):
            hint = (
                " A people it names does not exist in this re-simulated history (peoples born by a"
                " split are regenerated with new names), so it will keep being skipped."
            )
        self._end_anyway(event)
        self._emit(
            max(event.time, self.state.now),
            EventKind.NOTE,
            tuple(a for a in event.actors if self.state.knows(a)),  # (a lost split's child is gone)
            f"WARNING: pinned {event.kind.value} {event.id} could not happen ({reason[:200]}). "
            f"It said: {shown}{hint}",
            region=event.region,
            payload=payload,
        )

    def _push(
        self,
        time: float,
        kind: Literal[
            "act", "resolve", "lapse", "trade_lapse", "vassal_lapse", "disaster", "forced", "reign"
        ],
        *,
        people: str = "",
        war: frozenset[str] = frozenset(),
        war_started: float = 0.0,  # (also a "reign" item's start: stale if the ruler changed since)
        event: Event | None = None,
    ) -> None:
        self.seq += 1
        item = _Scheduled(time, self.seq, kind, people, war, war_started, event)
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
            id=self._next_id(),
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
        self._new_culture(pid, time, "founding")
        self._maybe_found_faith(pid, time)
        self._new_place(pid, region, time, "capital")
        self._crown(pid, time, "founding")

    def _schedule_action(self, pid: str, now: float) -> None:
        people = self.state.person(pid)
        pace = _MIN_ACTION_RATE + people.ambition
        wait = self.rng.expovariate(pace / self.ctx.params.action_interval)
        self._push(now + wait, "act", people=pid)

    # ---- decisions ---------------------------------------------------------------------

    def _act(self, pid: str, time: float) -> None:
        if not self.state.is_alive(pid) or self._dies_out(pid, time):
            return
        self._schedule_action(pid, time)
        if self.state.at_war(pid):
            self._maybe_open_front(pid, time)
            return
        params = self.ctx.params
        people = self.state.person(pid)
        capacity = self.state.capacity_of(pid)
        if capacity <= 0.0:
            return  # landless but alive: only a pinned extinction is pending, so nothing to decide
        pressure = self.state.population_at(pid, time) / capacity
        crowded = pressure >= params.expansion_threshold
        free = self._free_neighbors(pid, time)

        if self._try_split(pid, time) or self._try_isolation(pid, time):
            return

        eases = [self._route_ease(pid, r) for r in free] if free and crowded else []
        way_in = max(eases, default=1.0)
        if (
            free
            and crowded
            and self.rng.random()
            < ((0.2 + 0.7 * people.ambition) * way_in * (1.0 + _FAVOR_GROWTH * people.favor))
        ):
            region = self.rng.choices(
                free, weights=[self._appeal(r, time) * e for r, e in zip(free, eases, strict=True)]
            )[0]
            self._emit(
                time,
                EventKind.EXPANSION,
                (pid,),
                f"The {_p(pid)} settle {_r(region)}.",
                region=region,
            )
            self._maybe_settlement(pid, region, time, by_sea=False)
            return

        if crowded and not free and self._try_sea_settlement(pid, time):
            return

        if (
            self._try_revolt(pid, time)
            or self._try_alliance(pid, time)
            or self._try_trade(pid, time)
            or self._try_betrayal(pid, time, crowded, bool(free))
        ):
            return

        war_odds = params.war_chance * _WAR_SCALE * people.belligerence * self._crusade(pid)
        war_odds *= self._gift_factor(pid, "conqueror")
        if (crowded or not free) and self.rng.random() < war_odds:
            self._maybe_declare_war(pid, time)

    # ---- splitting ---------------------------------------------------------------------

    def _ever_born(self) -> int:
        """Peoples this history holds so far, dead ones included (the reducer's cap counts them)."""
        return len(self.ctx.peoples) + len(self.state.extra_peoples)

    def _may_split(self, pid: str) -> bool:
        """Whether ``pid`` could lose land to a new people at all (splitting on, room for another
        people, nothing pending that ends it); shared by every cause so none can drift."""
        params = self.ctx.params
        return not (
            params.split_chance <= 0.0
            or len(self.state.living()) >= params.max_peoples
            or self._ever_born() + 1 > MAX_TOTAL_PEOPLES
            or frozenset((pid,)) in self.pending["extinct"]  # (a pinned extinction awaits it)
        )

    def _try_split(self, pid: str, time: float) -> bool:
        """An overextended people may fracture: a province secedes, rebels rise, or it collapses.

        Overextension is the share of the map held against what its cohesion can bind
        (``cohesion_share * (0.5 + cohesion)``); a draw is only taken once it is exceeded, so
        well-bound peoples leave the random stream alone.
        """
        params = self.ctx.params
        if not self._may_split(pid):
            return False
        owned = sorted(self.state.regions_of.get(pid, ()))
        if len(owned) < _MIN_SPLIT_REGIONS:
            return False
        parent = self.state.person(pid)
        held = len(owned) / len(self.ctx.regions.regions)
        bound = params.cohesion_share * (0.5 + parent.cohesion) * self._gift_factor(pid, "builder")
        overextension = held / bound
        if overextension <= 1.0:
            return False
        if self.rng.random() >= min(1.0, params.split_chance * (overextension - 1.0)):
            return False
        if (
            held >= params.collapse_share
            and self.rng.random() < _COLLAPSE_ODDS
            and self._collapse(pid, parent, owned, time)
        ):
            return True
        civil_war = (
            self.rng.random() < _CIVIL_WAR_BASE + _CIVIL_WAR_BELLIGERENCE * parent.belligerence
        )
        return self._split(pid, parent, owned, time, civil_war=civil_war)

    def _holding_pieces(self, owned: list[int]) -> list[list[int]]:
        """A people's holdings as land-connected pieces, joined only over passable borders.

        Borders at least ``_ISOLATION_BARRIER`` hard (mountain walls, rivers) and sea links do not
        join regions, so a realm split by them is several pieces. Each is sorted; the list is
        ordered by its lowest region id.
        """
        held = set(owned)
        seen: set[int] = set()
        pieces: list[list[int]] = []
        for start in owned:
            if start in seen:
                continue
            piece = [start]
            seen.add(start)
            stack = [start]
            while stack:
                r = stack.pop()
                for n in sorted(self.ctx.regions.neighbors[r] & held):
                    if n not in seen and self._barrier(r, n) < _ISOLATION_BARRIER:
                        seen.add(n)
                        piece.append(n)
                        stack.append(n)
            pieces.append(sorted(piece))
        return pieces

    def _try_isolation(self, pid: str, time: float) -> bool:
        """A piece of the realm cut off from its core may secede peacefully.

        The core is the piece holding the capital (the richest, with several or none). The chance
        grows with the share of the realm that is cut off and shrinks with cohesion; it is only
        drawn when a piece is cut off, so an undivided realm (or ``isolation_effect`` 0) leaves
        the random stream alone. A piece that stays may instead drift into a regional culture
        (``_drift_region``, lore stream only, so it never changes a decision).
        """
        params = self.ctx.params
        if params.isolation_effect <= 0.0:
            return False
        owned = sorted(self.state.regions_of.get(pid, ()))
        if len(owned) < 2:
            return False
        pieces = self._holding_pieces(owned)
        if len(pieces) < 2:
            return False

        def weight(piece: list[int]) -> tuple[float, int]:
            return (sum(self.state.region_capacity(r) for r in piece), -piece[0])

        seats = {
            p.region
            for p in self.state.places.values()
            if p.kind == "capital" and p.fell is None and p.founder == pid and p.region in owned
        }
        seated = [piece for piece in pieces if seats & set(piece)]
        core = max(seated or pieces, key=weight)  # (the capital's piece, else the richest)
        cut_off = [p for p in pieces if p is not core]
        total = sum(self.state.region_capacity(r) for r in owned)
        if total <= 0.0:
            return False
        leaving = max(cut_off, key=weight)  # the largest cut-off piece is the one that secedes
        away = weight(leaving)[0] / total
        parent = self.state.person(pid)
        if self._may_split(pid):
            rate = (
                params.split_chance * params.isolation_effect * away * (1.0 - 0.5 * parent.cohesion)
            )
            if self.rng.random() < min(1.0, rate) and self._split(
                pid, parent, owned, time, civil_war=False, cut_off=leaving
            ):
                return True
        self._drift_region(pid, leaving, away, time)
        return False

    def _drift_region(self, pid: str, piece: list[int], away: float, time: float) -> None:
        """A cut-off piece that stays in the realm may grow into a culture of its own.

        The people keeps its culture; the piece's regions record a regional one (a ``culture``
        event with ``event.region`` set and ``payload.regions``) drifted from it. Pure lore: the
        roll and the names come from the lore stream and no rule reads the result, so it can never
        change a war. A piece that already has one is left alone, and the roll is only taken for a
        people that has a culture to drift from.
        """
        parent = self.state.culture_of.get(pid)
        if (
            self.ctx.params.split_chance
            <= 0.0  # (isolation is a splitting rule: no splits, no drift)
            or parent is None
            or any(self.state.regional_culture_of(r) for r in piece)
        ):
            return
        if self.lrng.random() >= min(
            1.0, _REGIONAL_DRIFT * self.ctx.params.isolation_effect * away
        ):
            return
        before = self.state.cultures[parent]
        name = lore.drift_name(self.lrng, before.name, self.culture_names)
        customs = lore.customs_for(self.lrng, before.customs)
        culture: dict[str, JsonValue] = {
            "id": self._next_culture_id(name),
            "name": name,
            "customs": list(customs),
            "parent": parent,
        }
        shown = [_r(r) for r in piece[:_LISTED_REGIONS]]
        listing = ", ".join(shown)
        if len(piece) > len(shown):
            rest = len(piece) - len(shown)
            listing += f" and {rest} other region{'s' if rest > 1 else ''}"
        elif len(shown) > 1:
            listing = f"{', '.join(shown[:-1])} and {shown[-1]}"
        self._emit(
            time,
            EventKind.CULTURE,
            (pid,),
            f"Cut off from the {before.name} heartland, {listing} grow "
            f"into a culture of their own within the {_p(pid)} realm: the {name}, who keep "
            f"{customs[0]}.",
            region=piece[0],
            payload={"culture": culture, "reason": "drift", "regions": list(piece)},
        )

    def _split(
        self,
        pid: str,
        parent: People,
        owned: list[int],
        time: float,
        *,
        civil_war: bool,
        cut_off: list[int] | None = None,
    ) -> bool:
        """A province breaks away: by secession, civil war, or (``cut_off`` given) isolation."""
        if cut_off is not None:
            regions = cut_off
        else:
            if civil_war:
                low, high = (self.ctx.params.civil_war_share * f for f in (0.75, 1.25))
            else:
                low, high = _SECESSION_SHARE
            wanted = max(1, min(len(owned) - 1, round(len(owned) * self.rng.uniform(low, high))))
            regions = self._breakaway(owned, wanted)
        share = self._capacity_share(regions, owned)
        floor = 2.0 * self.ctx.params.min_viable_population
        population = self.state.population_at(pid, time)
        if population * share < floor or population * (1.0 - share) < floor:
            return False  # neither side would survive
        child = self._new_people(parent)
        name = lore.war_name(self.lrng, "secession", self.war_names) if civil_war else None
        if cut_off is not None:
            text = (
                f"Cut off from the rest of the {_p(pid)} realm, {_r(regions[0])} "
                f"goes its own way as the {_p(child.id)}{_taking(regions[1:])}."
            )
        elif civil_war:
            text = (
                f"Rebels rise against the {_p(pid)}: the {_p(child.id)} seize "
                f"{_r(regions[0])} and the {name} begins{_taking(regions[1:])}."
            )
        else:
            text = (
                f"Discontent splits the {_p(pid)}: {_r(regions[0])} breaks away as the "
                f"{_p(child.id)}{_taking(regions[1:])}."
            )
        payload: dict[str, JsonValue] = {
            "child": people_payload(child),
            "cause": "isolation"
            if cut_off is not None
            else "civil_war"
            if civil_war
            else "secession",
            "regions": list(regions),
            "population_share": share,
        }
        if name:
            payload["war_name"] = name
        # A province that drifted into a regional culture takes it along: the child's culture is
        # that one (read before the split, while the parent still holds the regions).
        inherited = self.state.regional_culture_of_all(regions) or self.state.culture_of.get(pid)
        inherited_faith = self.state.faith_of.get(pid)
        self._emit(
            time,
            EventKind.SPLIT,
            (pid, child.id),
            text,
            region=regions[0],
            payload=payload,
        )
        self._schedule_action(child.id, time)
        isolated = cut_off is not None
        self._inherit_culture(child.id, inherited, time, civil_war=civil_war, isolated=isolated)
        self._inherit_faith(child.id, inherited_faith, time, civil_war=civil_war, isolated=isolated)
        self._seat_of_power(child.id, time)
        self._reseat(pid, time)  # (the province that left may have held its capital)
        self._crown(child.id, time, "secession")
        if civil_war:
            self._schedule_war_end(pair_key(child.id, pid), time)
        return True

    def _collapse(self, pid: str, parent: People, owned: list[int], time: float) -> bool:
        params = self.ctx.params
        successors = self.rng.randint(2, max(2, min(4, len(owned) // 3)))
        if (
            len(self.state.living()) + successors > params.max_peoples
            or self._ever_born() + successors > MAX_TOTAL_PEOPLES
        ):
            return False  # (max_peoples is a hard limit: a collapse must fit under it)
        groups = self._partition(owned, successors + 1)
        if groups is None or any(not g for g in groups):
            return False
        capacity = sum(self.state.region_capacity(r) for r in owned)
        population = self.state.population_at(pid, time)
        shares = [self._capacity_share(g, owned, total=capacity) for g in groups]
        floor = 2.0 * params.min_viable_population
        if any(population * s < floor for s in shares):
            return False
        if population * (1.0 - sum(shares)) < floor:
            return False  # the rump state would not survive
        children: list[People] = []
        for _ in groups:  # (one at a time, so siblings never share a name or id)
            children.append(self._new_people(parent, children))
        entries: list[JsonValue] = [
            {"child": people_payload(c), "regions": list(g), "population_share": share}
            for c, g, share in zip(children, groups, shares, strict=True)
        ]
        names = ", ".join(_p(c.id) for c in children)
        inherited = self.state.culture_of.get(pid)
        inherited_faith = self.state.faith_of.get(pid)
        self._emit(
            time,
            EventKind.COLLAPSE,
            (pid, *(c.id for c in children)),
            f"The realm of the {_p(pid)} shatters; {names} rise from its provinces.",
            region=groups[0][0],
            payload={"children": entries},
        )
        for child in children:
            self._schedule_action(child.id, time)
            self._inherit_culture(child.id, inherited, time, civil_war=False)
            self._inherit_faith(child.id, inherited_faith, time, civil_war=False)
            self._seat_of_power(child.id, time)
            self._crown(child.id, time, "secession")
        self._reseat(pid, time)  # (the rump state may have lost its capital)
        return True

    def _breakaway(self, owned: list[int], count: int) -> list[int]:
        """A connected set of up to ``count`` regions around a remote one (far from the centre)."""
        centroids = {r: self.ctx.regions.regions[r].centroid for r in owned}
        centre = _mean_point(list(centroids.values()))

        def far(r: int) -> tuple[float, int]:
            return (-math.dist(centroids[r], centre), r)

        remote = sorted(owned, key=far)[: max(1, len(owned) // 4)]
        seed = self.rng.choice(remote)

        def near_seed(r: int) -> tuple[float, int]:
            return (math.dist(centroids[r], centroids[seed]), r)

        # Grow outward over land borders, nearest first, so the breakaway is one connected piece;
        # if the seed's piece of the realm is smaller than ``count`` the province is just that.
        held = set(owned)
        taken = [seed]
        frontier = set(self.ctx.regions.neighbors_of(seed)) & held
        while len(taken) < count and frontier:
            nxt = min(frontier, key=near_seed)
            taken.append(nxt)
            frontier.discard(nxt)
            frontier |= (set(self.ctx.regions.neighbors_of(nxt)) & held) - set(taken)
        return sorted(taken)

    def _partition(self, owned: list[int], parts: int) -> list[list[int]] | None:
        """Cut ``owned`` into ``parts`` compact groups around spread-out seeds.

        Returns the ``parts - 1`` breakaway groups; the parent keeps the group around the centre.
        Groups follow land borders only (sea links are ignored), so a sea-settled holding stays a
        piece of its own.
        """
        if len(owned) < parts + 1:
            return None
        centroids = {r: self.ctx.regions.regions[r].centroid for r in owned}
        centre = _mean_point(list(centroids.values()))
        core = min(owned, key=lambda r: (math.dist(centroids[r], centre), r))
        seeds = [core]
        while len(seeds) < parts:  # farthest-point sampling keeps the groups spread out
            seeds.append(
                min(
                    (r for r in owned if r not in seeds),
                    key=lambda r: (
                        -min(math.dist(centroids[r], centroids[sd]) for sd in seeds),
                        r,
                    ),
                )
            )
        held = set(owned)
        buckets: dict[int, list[int]] = {sd: [] for sd in seeds}
        claimed: set[int] = set()
        # Each seed grows over land borders, nearest first, so groups stay connected.
        queue = [(0.0, sd, sd) for sd in seeds]  # (distance to the group's seed, region, seed)
        heapq.heapify(queue)
        while queue:
            _, r, sd = heapq.heappop(queue)
            if r in claimed:
                continue
            claimed.add(r)
            buckets[sd].append(r)
            for n in sorted(self.ctx.regions.neighbors_of(r) & held):
                if n not in claimed:
                    heapq.heappush(queue, (math.dist(centroids[n], centroids[sd]), n, sd))
        # A piece of the realm with no seed (across water) goes whole to the nearest seed.
        for r in owned:
            if r in claimed:
                continue
            piece: set[int] = set()
            todo = [r]
            while todo:
                x = todo.pop()
                if x not in piece:
                    piece.add(x)
                    todo.extend(self.ctx.regions.neighbors_of(x) & held - claimed - piece)
            claimed |= piece
            nearest = min(
                seeds,
                key=lambda sd: (min(math.dist(centroids[x], centroids[sd]) for x in piece), sd),
            )
            buckets[nearest].extend(piece)
        return [sorted(buckets[sd]) for sd in seeds[1:]]

    def _capacity_share(
        self, regions: list[int], owned: list[int], *, total: float | None = None
    ) -> float:
        whole = total if total is not None else sum(self.state.region_capacity(r) for r in owned)
        part = sum(self.state.region_capacity(r) for r in regions)
        return min(0.95, max(0.02, part / whole)) if whole > 0 else 0.5

    def _new_people(self, parent: People, siblings: Sequence[People] = ()) -> People:
        """A fresh people descended from ``parent``: a unique name, drifted traits, a nearby hue.

        Names and ids must be free in the world now, among ``siblings`` created in the same
        collapse, and among peoples that pinned events later in the history will bring into being.
        """
        taken_ids = {
            *self.ctx.peoples,
            *self.state.extra_peoples,
            *self.state.peoples,
            *(r.id for r in self.reserved_peoples),
            *(s.id for s in siblings),
        }
        taken_names = {
            p.name.casefold()
            for p in (
                *self.ctx.peoples.values(),
                *self.state.extra_peoples.values(),
                *self.reserved_peoples,
                *siblings,
            )
        }
        for _ in range(1000):
            name = make_name(self.rng)
            if name.casefold() not in taken_names and name.lower() not in taken_ids:
                break
        else:  # (a map this crowded with names is not realistic; fall back to a numbered name)
            name = f"{parent.name} {len(taken_ids) + 1}"
        base = re.sub(r"[^a-z0-9-]+", "-", name.lower()).strip("-")[:28] or "people"
        slug, number = base, 1
        while slug in taken_ids:
            number += 1
            slug = f"{base}-{number}"
        traits: dict[str, float] = {}
        for field_name in TRAIT_FIELDS:
            centre = getattr(parent, field_name)
            if field_name == "cohesion":
                centre = 0.5 * centre + 0.25  # a young people holds together near the middle
            value = self.rng.normalvariate(centre, _CHILD_TRAIT_DRIFT)
            traits[field_name] = round(min(0.95, max(0.05, value)), 2)
        r, g, b = (int(parent.color[i : i + 2], 16) / 255 for i in (1, 3, 5))
        hue, sat, val = colorsys.rgb_to_hsv(r, g, b)
        hue = (hue + self.rng.uniform(0.06, 0.14)) % 1.0
        cr, cg, cb = colorsys.hsv_to_rgb(hue, min(1.0, max(0.35, sat)), min(1.0, max(0.6, val)))
        color = f"#{round(cr * 255):02x}{round(cg * 255):02x}{round(cb * 255):02x}"
        return replace(People(id=slug, name=name, color=color, origin="split"), **traits)

    def _schedule_war_end(self, key: frozenset[str], time: float) -> None:
        duration = max(1.0, self.rng.expovariate(1.0 / self.ctx.params.war_duration))
        self._push(time + duration, "resolve", war=key, war_started=time)

    def _try_sea_settlement(self, pid: str, time: float) -> bool:
        """A crowded people with no free land may sail to an unclaimed coast across the water."""
        targets: dict[int, int] = {}  # target region -> owned region the boats leave from
        for origin in sorted(self.state.regions_of.get(pid, ())):
            for target in sorted(self.ctx.sea[origin]):
                if self._settleable(target, time):
                    held = targets.get(target)  # (leave from the shore with the narrowest crossing)
                    if held is None or self._gap_ease(origin, target) > self._gap_ease(
                        held, target
                    ):
                        targets[target] = origin
        if not targets:
            return False
        people = self.state.person(pid)
        best = max(self._gap_ease(origin, target) for target, origin in targets.items())
        chance = (
            self.ctx.params.sea_settlement_chance
            * (_SEA_SETTLER_BASE + (1.0 - _SEA_SETTLER_BASE) * people.seafaring)
            * best
        )
        if self.rng.random() >= chance:
            return False
        options = sorted(targets)
        weights = [self._appeal(r, time) * self._gap_ease(targets[r], r) for r in options]
        target = self.rng.choices(options, weights=weights)[0]
        origin = targets[target]
        self._emit(
            time,
            EventKind.EXPANSION,
            (pid,),
            f"The {_p(pid)} sail from {_r(origin)} and settle {_r(target)}.",
            region=target,
            payload={"by_sea": True, "from_region": origin},
        )
        self._maybe_settlement(pid, target, time, by_sea=True)
        return True

    def _gap_ease(self, a: int, b: int) -> float:
        """How easily boats cross between two linked regions: 1 / (1 + ``sea_gap_effect`` x gap /
        ``sea_range``), the gap being the boat distance in cells. Exactly 1.0 when the effect is
        off or the regions are not linked."""
        effect = self.ctx.params.sea_gap_effect
        gap = self.ctx.sea_gap.get((a, b) if a < b else (b, a))
        if effect <= 0.0 or gap is None:
            return 1.0
        return 1.0 / (1.0 + effect * gap / max(2.0, self.ctx.params.sea_range))

    def _sea_ease(self, pid: str, other: str) -> float:
        """The easiest boat crossing between two peoples' lands (1.0 if none, or off)."""
        if self.ctx.params.sea_gap_effect <= 0.0:
            return 1.0
        theirs = self.state.regions_of.get(other, ())
        ways = [
            self._gap_ease(r, n)
            for r in sorted(self.state.regions_of.get(pid, ()))
            for n in sorted(self.ctx.sea[r])
            if n in theirs
        ]
        return max(ways, default=1.0)

    def _settleable(self, region: int, time: float) -> bool:
        """Unclaimed, not still in ruins and not under a lake."""
        return (
            self.state.owner[region] is None
            and not self.state.is_ruined(region, time)
            and not self.state.scar_blocks(region, time)
        )

    def _free_neighbors(self, pid: str, time: float) -> list[int]:
        neighbors = self.ctx.regions.neighbors
        found = {
            n
            for r in self.state.regions_of.get(pid, ())
            for n in neighbors[r]
            if self._settleable(n, time)
        }
        return sorted(found)

    def _contacts(self, pid: str) -> tuple[set[str], set[str]]:
        """Living peoples whose land touches ``pid``'s, by land and by a sea link."""
        by_land: set[str] = set()
        by_sea: set[str] = set()
        for r in self.state.regions_of.get(pid, ()):
            for contacts, found in (
                (self.ctx.regions.neighbors[r], by_land),
                (self.ctx.sea[r], by_sea),
            ):
                for n in contacts:
                    other = self.state.owner[n]
                    if other is not None and other != pid:
                        found.add(other)
        return by_land, by_sea

    def _ease(self, a: int, b: int) -> float:
        """How easily one land border is crossed: 1 / (1 + ``barrier_effect`` x its barrier).

        Exactly 1.0 when the effect is off or the regions do not touch by land: ships cross
        water, not mountains, so a sea contact is deliberately unaffected by land barriers. A road
        between the two (``road_effect``) lowers the barrier to ``barrier x (1 - road_effect x
        road)``; with no road, or the effect at 0, the weight is exactly the roadless one.
        """
        effect = self.ctx.params.barrier_effect
        if effect <= 0.0:
            return 1.0
        barrier = self.ctx.regions.barrier(a, b)
        road = self.ctx.regions.road(a, b)
        if road > 0.0:  # a road eases the barrier it crosses (nothing to ease on open ground)
            barrier *= 1.0 - self.ctx.params.road_effect * road
        return 1.0 / (1.0 + effect * barrier)

    def _route_ease(self, pid: str, region: int) -> float:
        """The easiest way into ``region`` from the land ``pid`` holds (1.0 if only by sea)."""
        if self.ctx.params.barrier_effect <= 0.0:
            return 1.0
        mine = self.state.regions_of.get(pid, ())
        ways = [
            self._ease(r, region) for r in sorted(mine) if region in self.ctx.regions.neighbors[r]
        ]
        return max(ways, default=1.0)

    def _border_ease(self, pid: str, other: str, *, sea: bool = False) -> float:
        """The easiest crossing between two peoples (1.0 if none, or the effect is off).

        Land borders count by their barrier. With ``sea`` a sea link counts too, as a crossing of
        barrier ``_SEA_BARRIER``: harder than open ground, easier than a wall, so a walled-off
        neighbour is not weighed below a stranger across the water (alliances and trade). War
        targets leave it out: sailing to war already carries ``_SEA_WAR_WEIGHT``.
        """
        effect = self.ctx.params.barrier_effect
        if effect <= 0.0:
            return 1.0
        theirs = self.state.regions_of.get(other, ())
        ways = [
            self._ease(r, n)
            if n in self.ctx.regions.neighbors[r]
            else 1.0 / (1.0 + effect * _SEA_BARRIER)
            for r in sorted(self.state.regions_of.get(pid, ()))
            for n in sorted(self.ctx.reach[r] if sea else self.ctx.regions.neighbors[r])
            if n in theirs
        ]
        return max(ways, default=1.0)

    def _appeal(self, region: int, time: float | None = None) -> float:
        """How attractive a free region is to settle: its capacity, scaled by its value (both
        changed by a standing scar; exactly the plain product when no scar has ever been laid)."""
        if not self.state.scars:
            return self.ctx.capacity[region] * self.ctx.value[region]
        at = self.state.now if time is None else time
        scar = self.state.scar_at(region, at)
        factor = 1.0 if scar is None else scar.capacity_factor()
        return self.ctx.capacity[region] * factor * self._value(region, at)

    def _value(self, region: int, time: float | None = None) -> float:
        """How much a region is worth wanting: ``ctx.value``, more where a rich zone stands (only
        when ``land_value`` is on, like all value)."""
        value = self.ctx.value[region]
        land_value = self.ctx.params.land_value
        if land_value <= 0.0 or not self.state.scars:
            return value
        scar = self.state.scar_at(region, self.state.now if time is None else time)
        if scar is None or scar.kind != "rich":
            return value
        return value + land_value * SCAR_RICH_VALUE * scar.strength

    def _barrier(self, a: int, b: int) -> float:
        """The border between two regions, hardened where a lake, mountain or dead-zone scar
        stands on either side. The map's own barriers are never rebuilt; sea links ignore scars."""
        barrier = self.ctx.regions.barrier(a, b)
        if not self.state.scars:
            return barrier
        now = self.state.now
        return max(barrier, self.state.scar_barrier(a, now), self.state.scar_barrier(b, now))

    def _prize(self, pid: str, rival: str) -> float:
        """How much the land ``rival`` holds within ``pid``'s reach is worth fighting for.

        The mean value of those regions: exactly 1.0 when ``land_value`` is 0 (all regions equal).
        """
        if self.ctx.params.land_value <= 0.0:
            return 1.0
        mine = self.state.regions_of.get(pid, ())
        reach: set[int] = set()
        for r in sorted(mine):
            reach |= self.ctx.reach[r]
        theirs = [r for r in sorted(self.state.regions_of.get(rival, ())) if r in reach]
        if not theirs:
            return 1.0
        return sum(self._value(r) for r in theirs) / len(theirs)

    def _rival_peoples(self, pid: str, time: float) -> dict[str, bool]:
        """Peoples ``pid`` could attack now, mapped to whether contact is by sea only."""
        truce = self.ctx.params.truce_years
        by_land, by_sea = self._contacts(pid)
        rivals: dict[str, bool] = {}
        if pid in self.state.vassals:
            return rivals  # a vassal picks no wars of its own (it may revolt, which is its own act)
        for other in sorted(by_land | by_sea):
            key = pair_key(pid, other)
            if (
                key in self.state.wars
                or key in self.state.alliances
                or self.state.bound(pid, other)
            ):
                continue
            if self.state.at_war(other) and not self._may_take_front(other):
                continue
            if key in self.pending["war"]:
                continue  # a pinned war for this pair is waiting to happen
            last = self.state.last_war_end.get(key)
            if last is None or time - last >= truce:
                rivals[other] = other not in by_land
        return rivals

    # ---- diplomacy ---------------------------------------------------------------------

    def _try_alliance(self, pid: str, time: float) -> bool:
        """A diplomatic people may swear an alliance with a neighbour it is not fighting.

        Neighbours that are at war with one of ``pid``'s other neighbours are favoured: the
        enemy of my neighbour is my friend.
        """
        params = self.ctx.params
        if params.alliance_chance <= 0.0 or len(self.state.allies_of(pid)) >= _MAX_ALLIES:
            return False
        by_land, by_sea = self._contacts(pid)
        neighbours = by_land | by_sea
        options: list[str] = []
        weights: list[float] = []
        for other in sorted(neighbours):
            key = pair_key(pid, other)
            last_break = self.state.last_treaty_end.get(key)
            recent = last_break is not None and time - last_break < params.truce_years
            if key in self.state.alliances or key in self.state.wars or recent:
                continue
            if self.state.bound(pid, other):
                continue  # a suzerain and its vassal do not ally
            if key in self.pending["alliance"]:
                continue  # a pinned alliance for this pair is waiting to happen
            if len(self.state.allies_of(other)) >= _MAX_ALLIES:
                continue
            options.append(other)
            fights_a_neighbour = any(
                pair_key(other, n) in self.state.wars
                for n in neighbours
                if n != other and pair_key(pid, n) not in self.state.alliances
            )
            weights.append(
                (3.0 if fights_a_neighbour else 1.0)
                * self._kin(pid, other)
                * self._amity(pid, other)
                * self._border_ease(pid, other, sea=True)
            )
        if not options:
            return False
        mine = self.state.person(pid).sociability
        target = self.rng.choices(options, weights=weights)[0]
        theirs = self.state.person(target).sociability
        friendship = self._kin(pid, target) * self._amity(pid, target)
        if self.rng.random() >= params.alliance_chance * (mine + theirs) / 2.0 * friendship:
            return False
        self._emit(
            time,
            EventKind.ALLIANCE,
            (pid, target),
            f"The {_p(pid)} and the {_p(target)} swear an alliance.",
        )
        span = self.rng.expovariate(1.0 / params.alliance_duration)
        self._push(time + max(1.0, span), "lapse", war=pair_key(pid, target), war_started=time)
        self._exchange_faith(pid, target, time, "alliance")
        return True

    def _lapse(self, item: _Scheduled) -> None:
        since = self.state.alliances.get(item.war)
        if since is None or since != item.war_started:
            return  # already ended (betrayal, or a partner died out), or re-sworn since
        a, b = sorted(item.war)
        self._emit(
            item.time,
            EventKind.TREATY_BROKEN,
            (a, b),
            f"The alliance between the {_p(a)} and the {_p(b)} lapses.",
            payload={"reason": "lapsed"},
        )

    def _try_trade(self, pid: str, time: float) -> bool:
        """A diplomatic people may open a trade route with a neighbour (allies preferred)."""
        params = self.ctx.params
        if params.trade_chance <= 0.0 or len(self.state.trade_partners(pid)) >= TRADE_ROUTE_CAP:
            return False
        by_land, by_sea = self._contacts(pid)
        options: list[str] = []
        weights: list[float] = []
        for other in sorted(by_land | by_sea):
            key = pair_key(pid, other)
            if key in self.state.trade or key in self.state.wars or key in self.pending["trade"]:
                continue
            if len(self.state.trade_partners(other)) >= TRADE_ROUTE_CAP:
                continue
            options.append(other)
            weights.append(
                (2.0 if key in self.state.alliances else 1.0)
                * self._kin(pid, other)
                * self._amity(pid, other)
                * self._border_ease(pid, other, sea=True)
            )
        if not options:
            return False
        target = self.rng.choices(options, weights=weights)[0]
        mine = self.state.person(pid).mercantilism
        theirs = self.state.person(target).mercantilism
        friendship = self._kin(pid, target) * self._amity(pid, target)
        if self.rng.random() >= params.trade_chance * (mine + theirs) / 2.0 * friendship:
            return False
        self._emit(
            time,
            EventKind.TRADE,
            (pid, target),
            f"The {_p(pid)} and the {_p(target)} open a trade route.",
            payload={"action": "open"},
        )
        span = max(1.0, self.rng.expovariate(1.0 / params.trade_duration))
        self._push(time + span, "trade_lapse", war=pair_key(pid, target), war_started=time)
        self._exchange_faith(pid, target, time, "trade")
        return True

    def _trade_lapse(self, item: _Scheduled) -> None:
        since = self.state.trade.get(item.war)
        if since is None or since != item.war_started:
            return  # already closed (war, or a partner died out), or reopened since
        self._close_route(item.war, item.time, "lapsed")

    def _close_route(self, pair: frozenset[str], time: float, reason: str) -> None:
        a, b = sorted(pair)
        text = f"The trade route between the {_p(a)} and the {_p(b)} closes" + (
            " as war breaks out." if reason == "war" else "."
        )
        self._emit(
            time, EventKind.TRADE, (a, b), text, payload={"action": "close", "reason": reason}
        )

    def _try_betrayal(self, pid: str, time: float, crowded: bool, has_free_land: bool) -> bool:
        """A land-hungry, undiplomatic people may break faith with a neighbouring ally.

        Only the treaty is broken; whether war follows is up to the usual war decision.
        """
        if not crowded or has_free_land:
            return False
        people = self.state.person(pid)
        odds = self.ctx.params.betrayal_chance * _BETRAYAL_SCALE * (1.0 - people.honor)
        by_land, by_sea = self._contacts(pid)
        victims = [a for a in self.state.allies_of(pid) if a in by_land | by_sea]
        if not victims or self.rng.random() >= odds:
            return False
        victim = self.rng.choice(victims)
        self._emit(
            time,
            EventKind.TREATY_BROKEN,
            (pid, victim),
            f"The {_p(pid)} betray their alliance with the {_p(victim)}.",
            payload={"reason": "betrayal"},
        )
        return True  # any war that follows goes through the normal war rules and settings

    def _call_allies(self, aggressor: str, defender: str, time: float) -> None:
        """Allies of either side may join the war against the other principal."""
        chance = self.ctx.params.intervention_chance
        war = self.state.wars.get(pair_key(aggressor, defender))
        name = war.name if war is not None else None  # the war an ally joins keeps its name
        for principal, enemy in ((defender, aggressor), (aggressor, defender)):
            for ally in self.state.allies_of(principal):
                key = pair_key(ally, enemy)
                if (
                    key in self.state.wars
                    or key in self.state.alliances  # allied to both sides: stays neutral
                    or self.state.bound(ally, enemy)  # (a vassal never fights its suzerain's ally)
                ):
                    continue
                if self.ctx.params.front_strain > 0.0 and self._fronts(ally) >= _MAX_FRONTS:
                    continue  # (checked before the draw, so it costs none)
                # a dishonourable ally is a poor friend: honor scales the call by 0.5x to 1.5x
                if self.rng.random() < min(1.0, chance * (0.5 + self.state.person(ally).honor)):
                    call: dict[str, JsonValue] = {"intervention": True, "on_behalf_of": principal}
                    if name:
                        call.update({"war_name": name, "cause": "ally_call"})
                    self._declare(
                        ally,
                        enemy,
                        time,
                        call,
                        text=f"The {_p(ally)} join the {name or 'war'} against the {_p(enemy)}.",
                        call_allies=False,
                    )
            for backer in self._bound_to(principal):
                if self.state.bound(backer, enemy) or pair_key(backer, enemy) in self.state.wars:
                    continue
                if pair_key(backer, enemy) in self.state.alliances:
                    continue  # allied to the enemy: stays neutral
                if self.ctx.params.front_strain > 0.0 and self._fronts(backer) >= _MAX_FRONTS:
                    continue
                # a vassal answers its suzerain's call; a suzerain defends its vassal like an ally
                if backer in self.state.vassals:
                    odds = _VASSAL_CALL
                else:
                    odds = chance * (0.5 + self.state.person(backer).honor)
                if self.rng.random() < min(1.0, odds):
                    call = {"intervention": True, "on_behalf_of": principal}
                    if name:
                        call.update({"war_name": name, "cause": "ally_call"})
                    self._declare(
                        backer,
                        enemy,
                        time,
                        call,
                        text=f"The {_p(backer)} join the {name or 'war'} against the {_p(enemy)}.",
                        call_allies=False,
                    )

    def _bound_to(self, pid: str) -> list[str]:
        """The vassals of ``pid`` and its suzerain, if any: those tied to it by vassalage."""
        suzerain = self.state.suzerain_of(pid)
        return [*self.state.vassals_of(pid), *([suzerain] if suzerain is not None else [])]

    def _fronts(self, pid: str) -> int:
        """How many wars ``pid`` is fighting right now."""
        return sum(1 for key in self.state.wars if pid in key)

    def _may_take_front(self, pid: str) -> bool:
        """Could ``pid``, already at war, be dragged into another? Only with fronts switched on."""
        return self.ctx.params.front_strain > 0.0 and self._fronts(pid) < _MAX_FRONTS

    def _maybe_open_front(self, pid: str, time: float) -> None:
        """A people already at war may open another front, less readily the more it holds.

        Takes no draw unless fronts are on and the people can still take one. Unlike a first war it
        needs neither crowding nor the diplomacy rolls: a people already fighting is not idling.
        """
        params = self.ctx.params
        if not self._may_take_front(pid):
            return
        strain = 1.0 + params.front_strain * self._fronts(pid)
        people = self.state.person(pid)
        odds = params.war_chance * _WAR_SCALE * people.belligerence * self._crusade(pid) / strain
        if self.rng.random() < odds:
            self._maybe_declare_war(pid, time)

    def _maybe_declare_war(
        self, pid: str, time: float, *, cause: str | None = None, deed: str | None = None
    ) -> None:
        """``pid`` picks a rival and declares war; ``cause`` and ``deed`` are a key figure's."""
        if deed is not None and self.state.at_war(pid) and not self._may_take_front(pid):
            return  # (a conqueror cannot take on another front: silently skipped)
        rivals = self._rival_peoples(pid, time)
        if not rivals:
            return
        mine = self._strength(pid, time, defending=False)
        candidates = list(rivals)
        weights: list[float] = []
        for rival in candidates:
            odds = mine / self._strength(rival, time, defending=True)
            weight = min(_MAX_STRENGTH_ODDS, max(1.0 / _MAX_STRENGTH_ODDS, odds))
            weights.append(
                weight
                * (_SEA_WAR_WEIGHT * self._sea_ease(pid, rival) if rivals[rival] else 1.0)
                / self._kin(pid, rival)
                * self._zeal(pid, rival)
                * self._prize(pid, rival)
                * self._border_ease(pid, rival)
            )
        target = self.rng.choices(candidates, weights=weights)[0]
        naval = rivals[target]
        how = " across the sea" if naval else ""
        if cause is None:
            cause = lore.war_cause(
                self.state.person(pid),
                target,
                self._recent(),
                by_sea=naval,
                kinship=self.state.kinship(pid, target),
                bond=self.state.bond(pid, target),
            )
        name = lore.war_name(self.lrng, cause, self.war_names)
        payload: dict[str, JsonValue] = {"war_name": name, "cause": cause}
        if deed is not None:
            payload["deed"] = deed
        if naval:
            payload["by_sea"] = True
        self._declare(
            pid,
            target,
            time,
            payload,
            text=(
                f"In the {name}, the {_p(pid)} declare war on the {_p(target)}{how}, "
                f"{lore.CAUSE_PHRASES[cause]}."
            ),
        )

    def _declare(
        self,
        aggressor: str,
        defender: str,
        time: float,
        payload: dict[str, JsonValue] | None,
        *,
        text: str | None = None,
        call_allies: bool = True,
    ) -> None:
        if pair_key(aggressor, defender) in self.state.trade:
            self._close_route(pair_key(aggressor, defender), time, "war")
        self._emit(
            time,
            EventKind.WAR_DECLARED,
            (aggressor, defender),
            text or f"The {_p(aggressor)} declare war on the {_p(defender)}.",
            payload=payload,
        )
        duration = max(1.0, self.rng.expovariate(1.0 / self.ctx.params.war_duration))
        self._push(time + duration, "resolve", war=pair_key(aggressor, defender), war_started=time)
        if call_allies:
            self._call_allies(aggressor, defender, time)

    def _strength(self, pid: str, time: float, *, defending: bool) -> float:
        people: People = self.state.person(pid)
        base = self.state.population_at(pid, time) * (0.6 + 0.8 * people.martial)
        base *= 1.0 + _FAVOR_STRENGTH * people.favor
        base *= self._gift_factor(pid, "conqueror")
        bonus = self.ctx.params.defender_bonus if defending else 1.0
        # each war beyond the first divides the might a people can bring to any one of them
        spread = 1.0 + self.ctx.params.front_strain * max(0, self._fronts(pid) - 1)
        return max(base * bonus / spread, 1e-9)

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
        vassalize = False
        taken: list[int] = []
        battle: dict[str, JsonValue] | None = None
        commander: dict[str, JsonValue] | None = None
        if self.rng.random() < self.ctx.params.stalemate_chance:
            outcome = "stalemate"
            casualties = {
                a: self.rng.uniform(*_STALEMATE_CASUALTIES),
                d: self.rng.uniform(*_STALEMATE_CASUALTIES),
            }
            text = (
                f"The {war.name or 'war'} between the {_p(a)} and the {_p(d)} ends in a stalemate."
            )
        else:
            attacker_wins = self.rng.random() < p_attacker
            outcome = "attacker_victory" if attacker_wins else "defender_victory"
            winner, loser = (a, d) if attacker_wins else (d, a)
            p_win = p_attacker if attacker_wins else 1.0 - p_attacker
            # (the roll is only taken when a vassalage is possible at all; an overwhelming rout
            # may still end a people, so it never turns to vassalage)
            vassalize = (
                self.ctx.params.vassal_chance > 0.0
                and p_win < _OVERWHELMING
                and self._may_vassalize(winner, loser)
                and self.rng.random() < self.ctx.params.vassal_chance
            )
            taken = [] if vassalize else self._take_regions(winner, loser, p_win)
            casualties = {
                loser: self.rng.uniform(*_WAR_LOSER_CASUALTIES),
                winner: self.rng.uniform(*_WAR_WINNER_CASUALTIES),
            }
            land = (
                " and bind them as vassals" if vassalize else _taking(taken) or " but take no land"
            )
            battle = self._battle(winner, loser, taken)
            where = f" at {battle['name']}" if battle else ""
            commander = self._commander(winner)
            text = (
                f"The {_p(winner)} defeat the {_p(loser)}{where} under {commander['name']}{land}."
            )
        casualties = self._sheltered(casualties)
        payload: dict[str, JsonValue] = {
            "outcome": outcome,
            "winner": winner,
            "loser": loser,
            "regions_taken": list(taken),
            "casualties": dict(casualties),
        }
        if war.name:
            payload["war_name"] = war.name
        if battle:
            payload["battle"] = battle
        if commander:
            payload["commander"] = commander
        treaty = lore.treaty_name(
            self.lrng,
            outcome,
            str(battle["name"]) if battle else None,
            self.treaty_names,
        )
        payload["treaty"] = treaty
        text += f" It is sealed by {treaty}."
        self._emit(time, EventKind.WAR_ENDED, (a, d), text, payload=payload)
        if winner is not None and loser is not None and taken:  # a conquered people may convert
            self._spread_faith(winner, loser, time, "conquest")
        if winner is not None and battle:
            region = battle["region"]
            title = battle["name"]
            if isinstance(region, int) and isinstance(title, str):
                self._new_place(
                    winner, region, time, "battlefield", name=lore.battlefield_name(title)
                )
        for region in taken:  # conquered settlements may be sacked
            for place in self.state.standing_in(region):
                if place.kind in lore.SETTLEMENT_KINDS and self.frng.random() < _SACK:
                    self._fall(place, time, "war")
        for pid in (a, d):
            self._reseat(pid, time)
        for pid in (a, d):
            if self.state.is_alive(pid):
                self._dies_out(pid, time)
        if (
            vassalize
            and winner is not None
            and loser is not None
            and self.state.is_alive(winner)
            and self.state.is_alive(loser)
        ):
            self._submit(winner, loser, time, war.name)

    # ---- vassals -----------------------------------------------------------------------

    def _may_vassalize(self, suzerain: str, vassal: str) -> bool:
        """Could ``vassal`` bow to ``suzerain`` once this war ends? (Their own war is still open
        here, so it is judged as if that were over.)"""
        key = pair_key(suzerain, vassal)
        if key in self.pending["vassal"] or key in self.pending["war_end"]:
            return False  # a pinned fact for this pair is waiting; leave the moment to it
        if any(vassal in pinned for pinned in (*self.pending["alliance"], *self.pending["vassal"])):
            return False  # ...or a pinned alliance or submission that names the loser
        return self.state.can_submit(suzerain, vassal, war_over=True)

    def _submit(self, suzerain: str, vassal: str, time: float, war_name: str | None) -> None:
        """``vassal`` bows to ``suzerain``, and a lapse is scheduled for the day it is freed."""
        payload: dict[str, JsonValue] = {"action": "submit", "reason": "conquest"}
        if war_name:
            payload["war_name"] = war_name
        self._emit(
            time,
            EventKind.VASSAL,
            (suzerain, vassal),
            f"The {_p(vassal)} bow to the {_p(suzerain)} and pay tribute.",
            payload=payload,
        )
        if pair_key(suzerain, vassal) not in self.pending["vassal_end"]:
            self._schedule_vassal_lapse(suzerain, vassal, time, time)

    def _free_vassal(self, suzerain: str, vassal: str, time: float, reason: str) -> None:
        text = {
            "revolt": f"The {_p(vassal)} cast off the {_p(suzerain)}'s rule.",
            "war": f"The {_p(vassal)} are released from vassalage to the {_p(suzerain)} as war "
            "breaks out.",
        }.get(reason, f"The {_p(suzerain)} release the {_p(vassal)} from vassalage.")
        self._emit(
            time,
            EventKind.VASSAL,
            (suzerain, vassal),
            text,
            payload={"action": "release", "reason": reason},
        )

    def _schedule_vassal_lapse(self, suzerain: str, vassal: str, since: float, now: float) -> None:
        span = max(1.0, self.rng.expovariate(1.0 / self.ctx.params.vassal_years))
        self._push(
            now + span,
            "vassal_lapse",
            people=vassal,
            war=pair_key(suzerain, vassal),
            war_started=since,
        )

    def _vassal_lapse(self, item: _Scheduled) -> None:
        entry = self.state.vassals.get(item.people)
        if (
            entry is None
            or entry[1] != item.war_started
            or pair_key(entry[0], item.people) != item.war
        ):
            return  # already freed (revolt, war, or a death), or bound afresh since
        if item.war in self.pending["vassal_end"]:
            return  # a pinned release is waiting for this pair
        self._free_vassal(entry[0], item.people, item.time, "freed")

    def _try_revolt(self, pid: str, time: float) -> bool:
        """A vassal may rise against its suzerain: free itself, then fight the war it starts.

        Odds grow with how strong the vassal is beside its suzerain and double while the
        suzerain fights elsewhere; a belligerent people rises more readily. No draw is taken
        unless the people is a vassal (so none without vassals, or with ``revolt_chance`` 0).
        """
        entry = self.state.vassals.get(pid)
        chance = self.ctx.params.revolt_chance
        if entry is None or chance <= 0.0 or pair_key(entry[0], pid) in self.pending["vassal_end"]:
            return False  # (not a vassal, revolts off, or a pinned release is waiting)
        suzerain = entry[0]
        low, high = _REVOLT_STRENGTH
        ratio = self._strength(pid, time, defending=False) / self._strength(
            suzerain, time, defending=True
        )
        busy = _REVOLT_BUSY if self.state.at_war(suzerain) else 1.0
        belligerence = self.state.person(pid).belligerence
        odds = chance * _WAR_SCALE * (0.5 + belligerence) * min(high, max(low, ratio)) * busy
        if self.rng.random() >= min(1.0, odds):
            return False
        self._free_vassal(suzerain, pid, time, "revolt")
        name = lore.war_name(self.lrng, "rebellion", self.war_names)
        self._declare(
            pid,
            suzerain,
            time,
            {"war_name": name, "cause": "rebellion"},
            text=(
                f"In the {name}, the {_p(pid)} rise against the {_p(suzerain)}, "
                f"{lore.CAUSE_PHRASES['rebellion']}."
            ),
        )
        return True

    def _sheltered(self, casualties: dict[str, float]) -> dict[str, float]:
        """Casualty shares lightened by each people's favour (unchanged at 0; no draw)."""
        return {
            pid: share * (1.0 - _FAVOR_SHELTER * self.state.person(pid).favor)
            for pid, share in casualties.items()
        }

    def _battle(self, winner: str, loser: str, taken: list[int]) -> dict[str, JsonValue] | None:
        """The deciding battle: fought in a region the victor took, else on the loser's border."""
        # (the region is rolled on the fate stream: a battlefield counts toward a region's cap on
        # places, which decides whether a capital or city may stand there)
        if taken:
            region = self.frng.choice(sorted(taken))
        else:
            held = set(self.state.regions_of.get(winner, ()))
            frontier = [
                r for r in sorted(self.state.regions_of.get(loser, ())) if self.ctx.reach[r] & held
            ]
            if not frontier:
                return None
            region = self.frng.choice(frontier)
        return {"name": lore.battle_name(self.lrng), "region": region}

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
        rich = self.ctx.params.land_value > 0.0
        while len(taken) < count and border:
            if rich:  # richer border land is seized first (value 1 everywhere would be uniform)
                i = self.rng.choices(range(len(border)), weights=[self._value(r) for r in border])[
                    0
                ]
            else:
                i = self.rng.randrange(len(border))
            border[i], border[-1] = border[-1], border[i]
            pick = border.pop()
            queued.discard(pick)
            remaining.discard(pick)
            taken.append(pick)
            for n in sorted(neighbors[pick]):
                if n in remaining and n not in queued:
                    queued.add(n)
                    border.append(n)
        return taken

    # ---- natural disasters --------------------------------------------------------------

    def _schedule_disaster(self, now: float) -> None:
        rate = self.ctx.params.disaster_rate / 100.0  # per year
        if rate > 0.0:
            self._push(now + self.drng.expovariate(rate), "disaster")

    def _natural_disaster(self, time: float) -> None:
        """A disaster somewhere on the map; most strike empty land and are not recorded."""
        self._schedule_disaster(time)
        regions = self.ctx.regions.regions
        if self.drng.random() < self.ctx.params.cataclysm_chance:
            self.strike(
                time, "meteor", self.drng.randrange(len(regions)), self.drng.uniform(0.8, 1.0)
            )
            return
        if self.drng.random() < _PLAGUE_SHARE:
            self._plague(time)
            return
        epicentre = self.drng.randrange(len(regions))
        region = regions[epicentre]
        weights = dict(_DISASTER_WEIGHTS[region.dominant_terrain])
        if region.coastal and "flood" in weights:
            weights["flood"] *= _COASTAL_FLOOD_BOOST
        kinds = sorted(weights)
        kind = self.drng.choices(kinds, weights=[weights[k] for k in kinds])[0]
        self.strike(time, kind, epicentre, self.drng.betavariate(1.5, 4.0))

    def strike(self, time: float, kind: str, epicentre: int, severity: float) -> None:
        """Hit ``epicentre`` and the land around it (further out for worse disasters).

        Peoples lose population in proportion to how much of their land is hit; a bad enough
        disaster ruins the epicentre (and a meteor most of everything it hits), leaving
        the region unowned and unsettleable for ``ruin_years``. Disasters that touch no people, or
        cost them next to nothing, are not recorded; meteors always are.
        """
        meteor = kind == "meteor"
        share = _METEOR_REACH_SHARE if meteor else _REACH_SHARE
        hit = self._blast_zone(epicentre, 1 + int(severity * share * len(self.ctx.regions.regions)))
        owners = sorted({o for r in hit if (o := self.state.owner[r]) is not None})
        casualties: dict[str, float] = {}
        for pid in owners:
            owned = self.state.regions_of[pid]
            share = len(owned & set(hit)) / len(owned)
            fraction = severity * (0.15 + 0.55 * share) * self.drng.uniform(0.6, 1.0)
            casualties[pid] = min(0.97 if meteor else 0.9, fraction * (2.0 if meteor else 1.0))
        ruined: list[int] = []
        if meteor:
            ruined = [r for r in hit if self.drng.random() < _METEOR_RUIN_SHARE]
        if severity >= _RUIN_SEVERITY and epicentre not in ruined:
            ruined.append(epicentre)
        lost = sorted(r for r in ruined if self.state.owner[r] is not None)
        # (judged before favour lightens losses: favour never changes which disasters are recorded)
        if not meteor and not lost and max(casualties.values(), default=0.0) < _NOTABLE_LOSS:
            return
        scars = self._meteor_scars(time, severity, hit, ruined) if meteor else {}
        self._emit_disaster(
            time, kind, epicentre, severity, owners, hit, casualties, lost, ruined, scars
        )
        for pid in owners:
            if self.state.is_alive(pid):
                self._dies_out(pid, time)

    def _meteor_scars(
        self, time: float, severity: float, hit: list[int], ruined: list[int]
    ) -> dict[str, JsonValue]:
        """The scars a meteor leaves: crater lakes among the regions it ruined, rich ore in some
        others it hit. Rolled on the fate stream (they feed the rules), and only when
        ``scar_effect`` is on: off, no draw is taken and nothing is recorded."""
        effect = self.ctx.params.scar_effect
        if effect <= 0.0:
            return {}
        lakes = [
            r
            for r in sorted(set(ruined))
            if self.frng.random() < min(1.0, effect * _SCAR_LAKE_CHANCE)
        ]
        riches = [
            r
            for r in sorted(set(hit) - set(lakes))
            if self.frng.random() < min(1.0, effect * _SCAR_RICH_CHANCE)
        ]
        return scar_payload(self.ctx.params, time, severity, lakes, riches)

    def _emit_disaster(
        self,
        time: float,
        kind: str,
        epicentre: int,
        severity: float,
        owners: list[str],
        hit: list[int],
        casualties: dict[str, float],
        lost: list[int],
        ruined: list[int],
        scars: dict[str, JsonValue] | None = None,
    ) -> None:
        """Record a disaster, split into several same-time events if it touches many peoples.

        An event names at most MAX_ACTORS peoples, and the reducer needs every casualty entry's
        people among them, so a disaster that reaches more peoples is recorded in chunks, each
        with its own casualties and the ruined regions of its own peoples (ruined land nobody held
        goes in the first, and so are the scars a meteor leaves: the reducer commits the growth of
        whoever holds a scarred region, actor or not).
        """
        casualties = self._sheltered(casualties)
        recovers = time + self.ctx.params.ruin_years
        unowned = [r for r in ruined if r not in lost]  # (listed once, in the first chunk)
        chunks = [owners[i : i + MAX_ACTORS] for i in range(0, len(owners), MAX_ACTORS)] or [[]]
        for index, chunk in enumerate(chunks):
            members = set(chunk)
            mine = [r for r in lost if self.state.owner[r] in members]
            chunk_ruins = sorted(mine + (unowned if index == 0 else []))
            payload: dict[str, JsonValue] = {
                "type": kind,
                "severity": severity,
                "regions": list(hit),
                "casualties": {p: casualties[p] for p in chunk if p in casualties},
                "lost_regions": list[JsonValue](mine),
                "ruins": {str(r): recovers for r in chunk_ruins},
            }
            if scars and index == 0:
                payload["scars"] = scars
            self._emit(
                time,
                EventKind.DISASTER,
                tuple(chunk),
                _disaster_text(
                    kind,
                    epicentre,
                    severity,
                    chunk,
                    len(chunk_ruins),
                    scars if index == 0 else None,
                ),
                region=epicentre,
                payload=payload,
            )
            self._ruin_places(chunk_ruins, time, "disaster")
            for pid in chunk:
                self._reseat(pid, time)

    def _blast_zone(self, epicentre: int, size: int) -> list[int]:
        """The ``size`` land regions nearest ``epicentre`` (spreading across shared borders)."""
        return blast_zone(self.ctx.regions, epicentre, size)

    def _plague(self, time: float) -> None:
        """A sickness in one people (bigger peoples catch it more often) that may spread."""
        living = [pid for pid in self.state.living() if self.state.regions_of[pid]]
        if not living:  # (a landless people kept alive by a pinned extinction has nobody to infect)
            return
        weights = [self.state.population_at(pid, time) for pid in living]
        if not any(weights):
            weights = [1.0] * len(living)
        victim = self.drng.choices(living, weights=weights)[0]
        epicentre = self.drng.choice(sorted(self.state.regions_of[victim]))
        by_land, by_sea = self._contacts(victim)
        reachable = sorted(
            (
                by_land
                | by_sea
                | set(self.state.allies_of(victim))
                | set(self.state.trade_partners(victim))
            )
            - {victim}
        )
        sick = [victim] + [o for o in reachable if self.drng.random() < _PLAGUE_SPREAD]
        severity = min(1.0, 0.8 * self.drng.betavariate(2.0, 4.0))
        casualties = {pid: min(0.6, severity * self.drng.uniform(0.3, 0.8)) for pid in sick}
        owners = tuple(sorted(sick))  # (chunked into events of at most MAX_ACTORS peoples)
        self._emit_disaster(
            time, "plague", epicentre, severity, list(owners), [], casualties, [], []
        )
        for pid in owners:
            if self.state.is_alive(pid):
                self._dies_out(pid, time)

    def _dies_out(self, pid: str, time: float) -> bool:
        """Emit an extinction if ``pid`` can no longer sustain a viable population."""
        if self.state.population_at(pid, time) >= self.ctx.params.min_viable_population:
            return False
        if frozenset((pid,)) in self.pending["extinct"]:
            return False  # a pinned extinction for this people is waiting; let that one happen
        self._emit(time, EventKind.EXTINCTION, (pid,), f"The {_p(pid)} pass out of history.")
        return True


def _mean_point(points: list[tuple[float, ...]]) -> tuple[float, ...]:
    """The average of some centroids, coordinate by coordinate (any number of dimensions)."""
    return tuple(sum(p[i] for p in points) / len(points) for i in range(len(points[0])))


def blast_zone(regions: RegionGraph, epicentre: int, size: int) -> list[int]:
    """The ``size`` land regions nearest ``epicentre`` (spreading across shared borders)."""
    centre = regions.regions[epicentre].centroid
    seen = {epicentre}
    frontier = [epicentre]
    while len(seen) < size and frontier:
        layer = {n for r in frontier for n in regions.neighbors[r]} - seen
        ordered = sorted(
            layer, key=lambda r: (centroid_distance_sq(regions.regions[r].centroid, centre), r)
        )
        frontier = ordered[: size - len(seen)]
        seen.update(frontier)
    return sorted(seen)


@dataclass(frozen=True)
class DisasterPlan:
    """A disaster the DM orders, worked out from the world then (see ``plan_disaster``)."""

    actors: tuple[str, ...]
    region: int
    text: str
    payload: dict[str, JsonValue]


def plan_disaster(
    ctx: SimContext, state: WorldState, time: float, kind: str, epicentre: int, severity: float
) -> DisasterPlan:
    """The event fields of a disaster of ``kind`` at ``epicentre``, with no dice.

    Uses the same reach, ruin threshold and loss formula as a natural one, but every roll takes
    its mean (a natural disaster's losses are 0.6 to 1.0 of the formula, a meteor ruins the
    nearest 60% of what it hits), and peoples sheltered by favour lose less. At most
    ``MAX_ACTORS`` peoples are named, the most affected first.
    """
    meteor = kind == "meteor"
    regions = ctx.regions
    nearest: list[int] = []
    if kind == "plague":
        hit: list[int] = []
        owner = state.owner[epicentre]
        owners = [owner] if owner is not None else []
        casualties = {pid: min(0.6, severity * 0.55) for pid in owners}
        ruined: list[int] = []
    else:
        share = _METEOR_REACH_SHARE if meteor else _REACH_SHARE
        hit = blast_zone(regions, epicentre, 1 + int(severity * share * len(regions.regions)))
        owners = sorted({o for r in hit if (o := state.owner[r]) is not None})
        casualties = {}
        for pid in owners:
            held = state.regions_of[pid]
            fraction = severity * (0.15 + 0.55 * len(held & set(hit)) / len(held)) * 0.8
            casualties[pid] = min(0.97 if meteor else 0.9, fraction * (2.0 if meteor else 1.0))
        centre = regions.regions[epicentre].centroid
        nearest = sorted(
            hit, key=lambda r: (centroid_distance_sq(regions.regions[r].centroid, centre), r)
        )
        ruined = nearest[: round(len(hit) * _METEOR_RUIN_SHARE)] if meteor else []
        if severity >= _RUIN_SEVERITY and epicentre not in ruined:
            ruined.append(epicentre)
    owners = sorted(owners, key=lambda pid: (-casualties.get(pid, 0.0), pid))[:MAX_ACTORS]
    named = set(owners)
    casualties = {
        pid: share * (1.0 - _FAVOR_SHELTER * state.person(pid).favor)
        for pid, share in casualties.items()
        if pid in named
    }
    lost = sorted(r for r in ruined if state.owner[r] in named)
    ruined = sorted(r for r in ruined if state.owner[r] is None or state.owner[r] in named)
    recovers = time + ctx.params.ruin_years
    payload: dict[str, JsonValue] = {
        "type": kind,
        "severity": severity,
        "regions": list[JsonValue](hit),
        "casualties": dict[str, JsonValue](casualties),
        "lost_regions": list[JsonValue](lost),
        "ruins": {str(r): recovers for r in ruined},
    }
    scars: dict[str, JsonValue] = {}
    if meteor and ctx.params.scar_effect > 0.0:  # (the nearest ruined become lakes: mean rolls)
        effect = ctx.params.scar_effect
        lakes = [r for r in nearest if r in ruined][
            : round(len(ruined) * min(1.0, effect * _SCAR_LAKE_CHANCE))
        ]
        others = [r for r in nearest if r not in lakes]
        riches = others[: round(len(others) * min(1.0, effect * _SCAR_RICH_CHANCE))]
        scars = scar_payload(ctx.params, time, severity, lakes, riches)
        if scars:
            payload["scars"] = scars
    people_ids = sorted(owners)
    return DisasterPlan(
        tuple(people_ids),
        epicentre,
        _disaster_text(kind, epicentre, severity, people_ids, len(ruined), scars),
        payload,
    )


def scar_payload(
    params: SimParams, time: float, severity: float, lakes: list[int], riches: list[int]
) -> dict[str, JsonValue]:
    """A disaster's ``payload.scars``: every fact (kind, start, end, strength) written out, so that
    changing ``scar_lake_years`` later cannot change a saved history. A lake ends after
    ``scar_lake_years`` (never, if that is 0); rich ground lasts for ever."""
    until: float | None = time + params.scar_lake_years if params.scar_lake_years > 0.0 else None
    scars: dict[str, JsonValue] = {}
    for r in lakes:
        scars[str(r)] = {"kind": "lake", "from": time, "until": until, "strength": 1.0}
    for r in riches:
        strength = round(0.5 + 0.5 * severity, 3)
        scars[str(r)] = {"kind": "rich", "from": time, "until": None, "strength": strength}
    return scars


def _scar_text(scars: dict[str, JsonValue]) -> str:
    """One flavour sentence for a meteor's scars (fixed wording: it draws nothing)."""
    kinds = {
        int(r): v.get("kind")
        for r, v in sorted(scars.items(), key=lambda kv: int(kv[0]))
        if isinstance(v, dict) and r.isdigit()
    }
    lakes = [r for r, k in kinds.items() if k == "lake"]
    rich = [r for r, k in kinds.items() if k == "rich"]
    parts: list[str] = []
    if lakes:
        parts.append(
            f"a crater lake fills {_r(lakes[0])}"
            if len(lakes) == 1
            else f"crater lakes fill {len(lakes)} regions"
        )
    if rich:
        parts.append(
            f"rich ore lies bare in {_r(rich[0])}"
            if len(rich) == 1
            else f"rich ore lies bare in {len(rich)} regions"
        )
    if not parts:
        return ""
    sentence = "; ".join(parts)
    return f" {sentence[0].upper()}{sentence[1:]}."


def _disaster_text(
    kind: str,
    epicentre: int,
    severity: float,
    owners: list[str],
    ruined: int = 0,
    scars: dict[str, JsonValue] | None = None,
) -> str:
    text = _disaster_head(kind, epicentre, severity, owners, ruined)
    return text + _scar_text(scars) if scars else text


def _disaster_head(
    kind: str, epicentre: int, severity: float, owners: list[str], ruined: int
) -> str:
    where = _r(epicentre)
    if kind == "meteor":
        text = f"A meteor falls on {where}: a cataclysm"
    else:
        adjective = (
            "minor"
            if severity < 0.2
            else "serious"
            if severity < 0.5
            else "terrible"
            if severity < 0.8
            else "catastrophic"
        )
        text = f"A {adjective} {_DISASTER_PHRASES[kind]} {where}"
    land = "the land lies in ruins" if ruined == 1 else f"{ruined} regions lie in ruins"
    if not owners:
        return f"{text}; {land}." if ruined else text + "."
    names = [f"the {_p(o)}" for o in owners]
    if len(names) > 3:
        text += f"; {len(names)} peoples suffer"
    else:
        joined = names[0] if len(names) == 1 else f"{', '.join(names[:-1])} and {names[-1]}"
        text += f"; {joined} suffer"
    return f"{text}, and {land}." if ruined else text + "."
