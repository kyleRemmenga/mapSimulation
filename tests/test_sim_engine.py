import random

import numpy as np
import pytest
from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st

from mapsimulation.mapgrid import Terrain
from mapsimulation.model import TRAIT_FIELDS, Event, EventKind, People, SimParams
from mapsimulation.sim.engine import SimResult, simulate
from mapsimulation.sim.setup import assign_homes
from mapsimulation.sim.state import MAX_VASSALS, SimContext, pair_key
from sim_helpers import make_ctx, make_people, replay

K = EventKind


def run(ctx: SimContext, *, seed: int = 1, start: float = 0.0, end: float = 600.0) -> SimResult:
    peoples = tuple(ctx.peoples.values())
    homes = assign_homes(peoples, ctx, random.Random(seed))
    return simulate(ctx, homes, rng=random.Random(seed), start=start, end=end)


def kinds(events: tuple[Event, ...], kind: EventKind) -> list[Event]:
    return [e for e in events if e.kind == kind]


def check_history(ctx: SimContext, result: SimResult, start: float, end: float) -> None:
    """Invariants any legitimate history must satisfy."""
    events = result.events
    assert [e.id for e in events] == [f"e{i:06d}" for i in range(1, len(events) + 1)]
    times = [e.time for e in events]
    assert times == sorted(times)
    assert all(start <= t <= end for t in times)
    dead: set[str] = set()
    for e in events:
        assert all(a in ctx.peoples or a in result.state.extra_peoples for a in e.actors)
        if e.kind != K.EXTINCTION:
            assert not dead & set(e.actors), f"{e.id}: extinct people acted"
        else:
            dead.update(e.actors)
    # live state equals a pure replay of the emitted events
    assert replay(ctx, events, start).snapshot() == result.state.snapshot()
    state = result.state
    for region, owner in enumerate(state.owner):
        if owner is not None:
            assert state.is_alive(owner)
            assert region in state.regions_of[owner]
    for pid, owned in state.regions_of.items():
        assert all(state.owner[r] == pid for r in owned)
        if not state.is_alive(pid):
            assert not owned
    assert all(s.population >= 0 for s in state.peoples.values())
    for key in state.wars:
        assert all(state.is_alive(p) for p in key)
    for key in state.alliances:
        assert all(state.is_alive(p) for p in key)
        assert key not in state.wars  # allies never fight each other
    for key in state.trade:
        assert all(state.is_alive(p) for p in key)
        assert key not in state.wars  # trading partners never fight each other
    for vassal, (suzerain, _) in state.vassals.items():
        assert state.is_alive(vassal)
        assert state.is_alive(suzerain)
        assert suzerain not in state.vassals  # no chains: a suzerain is no one's vassal
        assert pair_key(vassal, suzerain) not in state.wars  # a vassal and its suzerain never fight
        assert pair_key(vassal, suzerain) not in state.alliances
    assert all(len(state.vassals_of(pid)) <= MAX_VASSALS for pid in state.peoples)
    declared = {pair_key(*e.actors) for e in kinds(events, K.WAR_DECLARED)}
    declared |= {  # a civil war begins with the split that creates the rebels
        pair_key(*e.actors) for e in kinds(events, K.SPLIT) if e.payload.get("cause") == "civil_war"
    }
    assert {pair_key(*e.actors) for e in kinds(events, K.WAR_ENDED)} <= declared


def two_peoples(**traits: float) -> tuple[People, People]:
    return make_people("a", **traits), make_people("b", **traits)


# ---- determinism ------------------------------------------------------------------------


def test_same_seed_gives_identical_history() -> None:
    ctx = make_ctx(
        width=30, height=20, peoples=(*two_peoples(belligerence=0.9, martial=0.9), make_people("c"))
    )
    assert run(ctx, seed=7).events == run(ctx, seed=7).events


def test_different_seeds_give_different_histories() -> None:
    ctx = make_ctx(
        width=30, height=20, peoples=(*two_peoples(belligerence=0.9, martial=0.9), make_people("c"))
    )
    histories = {repr(run(ctx, seed=s).events) for s in range(5)}
    assert len(histories) > 1


def test_replaying_events_reproduces_the_live_state() -> None:
    ctx = make_ctx(
        width=30, height=20, peoples=(*two_peoples(belligerence=0.9, martial=0.9), make_people("c"))
    )
    result = run(ctx, seed=3)
    assert len(result.events) > 10
    check_history(ctx, result, 0.0, 600.0)


# ---- behavior ---------------------------------------------------------------------------


def test_lone_people_fills_the_map_and_never_fights() -> None:
    ctx = make_ctx(width=16, height=10, peoples=(make_people("a", ambition=1.0, seafaring=1.0),))
    result = run(ctx, end=3000.0)
    assert not kinds(result.events, K.WAR_DECLARED)
    assert all(owner == "a" for owner in result.state.owner)
    assert len(kinds(result.events, K.EXPANSION)) == len(ctx.regions.regions) - 1
    check_history(ctx, result, 0.0, 3000.0)


def test_founding_happens_first_at_start_time() -> None:
    ctx = make_ctx(peoples=two_peoples())
    result = run(ctx, start=100.0, end=100.0)
    assert [e.kind for e in result.events if e.kind not in (K.FAITH, K.PLACE)] == [
        K.FOUNDING,
        K.CULTURE,
        K.SUCCESSION,
        K.FOUNDING,
        K.CULTURE,
        K.SUCCESSION,
    ]
    assert {e.time for e in result.events} == {100.0}
    # each founding is followed by its people's culture and first ruler
    lore_only = [e for e in result.events if e.kind not in (K.FAITH, K.PLACE)]
    for trio in (lore_only[0:3], lore_only[3:6]):
        assert len({e.actors for e in trio}) == 1
        assert all(e.payload.get("reason") == "founding" for e in trio[1:])
    for faith in (e for e in result.events if e.kind == K.FAITH):  # (a people may have none)
        assert faith.payload["via"] == "founding"


def test_pacifists_never_declare_war() -> None:
    ctx = make_ctx(width=20, height=10, peoples=two_peoples(belligerence=0.0, martial=0.0))
    result = run(ctx, end=2000.0)
    assert not kinds(result.events, K.WAR_DECLARED)
    assert kinds(result.events, K.EXPANSION)


def test_war_chance_zero_means_no_wars() -> None:
    ctx = make_ctx(
        width=20,
        height=10,
        peoples=two_peoples(belligerence=1.0, martial=1.0),
        params=SimParams(war_chance=0.0),
    )
    assert not kinds(run(ctx, end=2000.0).events, K.WAR_DECLARED)


def test_aggressive_neighbors_fight_and_someone_can_be_destroyed() -> None:
    ctx = make_ctx(
        width=24,
        height=12,
        peoples=two_peoples(belligerence=1.0, martial=1.0, ambition=0.5, seafaring=0.2),
    )
    outcomes: set[str] = set()
    extinct = 0
    for seed in range(20):
        result = run(ctx, seed=seed, end=1500.0)
        check_history(ctx, result, 0.0, 1500.0)
        outcomes |= {str(e.payload["outcome"]) for e in kinds(result.events, K.WAR_ENDED)}
        extinct += len(kinds(result.events, K.EXTINCTION))
    assert {"attacker_victory", "defender_victory", "stalemate"} <= outcomes
    assert extinct > 0


def test_busy_peoples_do_not_expand_or_declare_during_a_war() -> None:
    ctx = make_ctx(
        width=30, height=20, peoples=(*two_peoples(belligerence=1.0, martial=1.0), make_people("c"))
    )
    result = run(ctx, seed=2, end=1500.0)
    open_wars: dict[frozenset[str], float] = {}
    for e in result.events:
        if e.kind == K.WAR_DECLARED:
            if not e.payload.get("intervention"):  # allies are pulled in; others choose freely
                assert not any(set(e.actors) & set(k) for k in open_wars)
            open_wars[pair_key(*e.actors)] = e.time
        elif e.kind == K.WAR_ENDED:
            del open_wars[pair_key(*e.actors)]
        elif e.kind == K.EXTINCTION:  # a people dying out ends every war it was in, unrecorded
            for key in [k for k in open_wars if e.actors[0] in k]:
                del open_wars[key]
        elif e.kind == K.EXPANSION:
            assert not any(e.actors[0] in k for k in open_wars)


def test_truce_separates_wars_between_the_same_pair() -> None:
    params = SimParams(truce_years=50.0)
    ctx = make_ctx(
        width=24, height=12, peoples=two_peoples(belligerence=1.0, martial=1.0), params=params
    )
    for seed in range(8):
        result = run(ctx, seed=seed, end=2000.0)
        last_end: dict[frozenset[str], float] = {}
        for e in result.events:
            key = pair_key(*e.actors) if len(e.actors) == 2 else None
            if key is None:
                continue
            if e.kind == K.WAR_DECLARED and key in last_end:
                assert e.time - last_end[key] >= 50.0
            if e.kind == K.WAR_ENDED:
                last_end[key] = e.time


def test_all_stalemates_leave_the_map_untouched() -> None:
    params = SimParams(stalemate_chance=1.0)
    ctx = make_ctx(
        width=24, height=12, peoples=two_peoples(belligerence=1.0, martial=1.0), params=params
    )
    result = run(ctx, end=2000.0)
    ends = kinds(result.events, K.WAR_ENDED)
    assert ends
    assert all(
        e.payload["outcome"] == "stalemate" and e.payload["regions_taken"] == [] for e in ends
    )
    check_history(ctx, result, 0.0, 2000.0)


def test_conquered_regions_move_to_the_winner() -> None:
    ctx = make_ctx(
        width=24,
        height=12,
        peoples=two_peoples(belligerence=1.0, martial=1.0, ambition=0.0, seafaring=0.0),
    )
    for seed in range(12):
        result = run(ctx, seed=seed, end=1500.0)
        conquests = [e for e in kinds(result.events, K.WAR_ENDED) if e.payload["regions_taken"]]
        if conquests:
            first = conquests[0]
            assert first.payload["winner"] in first.actors
            return
    pytest.fail("no conquest occurred in any seed")


def test_a_people_that_falls_below_viable_size_dies_out_even_with_land() -> None:
    params = SimParams(min_viable_population=2500.0, stalemate_chance=0.0)
    ctx = make_ctx(
        width=24, height=12, peoples=two_peoples(belligerence=1.0, martial=1.0), params=params
    )
    for seed in range(20):
        result = run(ctx, seed=seed, end=800.0)
        check_history(ctx, result, 0.0, 800.0)
        for i, e in enumerate(result.events):
            if e.kind != K.EXTINCTION:
                continue
            before = replay(ctx, result.events[:i])
            if before.regions_of.get(e.actors[0]):
                after = replay(ctx, result.events[: i + 1])
                assert not after.is_alive(e.actors[0])
                assert not after.regions_of[e.actors[0]]  # its land became unowned
                return
    pytest.fail("no people died out while still holding land")


# ---- randomized invariants --------------------------------------------------------------


@settings(max_examples=40, deadline=None, suppress_health_check=[HealthCheck.too_slow])
@given(
    st.integers(6, 16),
    st.integers(6, 16),
    st.integers(0, 2**32 - 1),
    st.integers(0, 2**32 - 1),
    st.integers(2, 5),
    st.lists(st.floats(0, 1), min_size=21, max_size=21),
)
def test_invariants_on_random_worlds(
    w: int, h: int, map_seed: int, seed: int, n_peoples: int, traits: list[float]
) -> None:
    rng = np.random.default_rng(map_seed)
    cells = rng.integers(1, len(Terrain), size=(h, w), dtype=np.uint8)
    peoples = tuple(
        make_people(f"p{i}", **{f: traits[(7 * i + k) % 21] for k, f in enumerate(TRAIT_FIELDS)})
        for i in range(n_peoples)
    )
    ctx = make_ctx(
        cells, target=6, peoples=peoples, map_seed=map_seed % 1000, disasters=True, splits=True
    )
    if len(ctx.regions.regions) < n_peoples:
        return
    result = run(ctx, seed=seed, end=400.0)
    check_history(ctx, result, 0.0, 400.0)
    assert run(ctx, seed=seed, end=400.0).events == result.events
