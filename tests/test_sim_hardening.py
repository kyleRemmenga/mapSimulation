"""Regression tests for reviewer findings: numerics, placement, validation, determinism."""

import hashlib
import json
import os
import random
import subprocess
import sys
import time
from pathlib import Path

import numpy as np
import pytest
from hypothesis import assume, given, settings
from hypothesis import strategies as st
from pydantic import TypeAdapter

from cartulary.mapgrid import Terrain
from cartulary.model import Event, EventKind, ProjectConfig, SimParams
from cartulary.project import ProjectError
from cartulary.sim.engine import SimResult, _Engine, _Scheduled, simulate  # pyright: ignore[reportPrivateUsage]
from cartulary.sim.run import MAX_SPAN_YEARS, fill_peoples, simulate_project
from cartulary.sim.setup import assign_homes
from cartulary.sim.state import InvalidEventError, SimContext, WorldState, pair_key, replay
from cartulary.storage import load_project, save_project
from sim_helpers import make_ctx, make_event, make_people
from test_sim_engine import check_history
from test_sim_setup_run import map_png, project

K = EventKind
EVENT_ADAPTER = TypeAdapter(Event)


def taken_count(payload: dict[str, object]) -> int:
    taken = payload["regions_taken"]
    assert isinstance(taken, list)
    return len(taken)  # pyright: ignore[reportUnknownArgumentType]


def digest(events: tuple[Event, ...]) -> str:
    blob = b"\n".join(EVENT_ADAPTER.dump_json(e) for e in events)
    return hashlib.sha256(blob).hexdigest()


def reference_run(params: SimParams | None = None) -> SimResult:
    peoples = tuple(
        make_people(f"p{i}", belligerence=0.3 + 0.1 * i, martial=0.3 + 0.1 * i) for i in range(5)
    )
    ctx = make_ctx(
        width=40,
        height=30,
        target=40,
        peoples=peoples,
        disasters=True,
        splits=True,
        vassals=True,
        figures=True,
        params=params,
    )
    homes = assign_homes(peoples, ctx, random.Random(11))
    return simulate(ctx, homes, rng=random.Random(11), start=0.0, end=1000.0)


# ---- determinism ------------------------------------------------------------------------

# (Key figures are on in the reference run: it holds a builder, two reformers and two conquerors,
# so GOLDEN changed when they arrived; DECISIONS, with figures off, did not.)
# (The reference run holds no isolation split either; tests/test_isolation.py covers that rule.
# Its digest last changed when regional drift began rolling on the lore stream: no event added,
# but later lore names shifted; the decisions are identical, as DECISIONS shows.)
# (The reference map is flat, so it has no border barriers: barrier_effect is not exercised here,
# but in tests/test_barrier_effect.py.)
GOLDEN = "4f62760a505daa76ee95fb60c4a3505df930562bbb4e29c0fdbe6aec6c9fbbfb"


LORE_KEYS = frozenset({"war_name", "cause", "battle", "commander", "treaty"})
LORE_KINDS = frozenset({K.SUCCESSION, K.CULTURE, K.FAITH, K.PLACE})
# Rules that read lore (kinship) are switched off for the decisions pin, which therefore holds the
# history exactly as it was before cultures existed.
NO_LORE_RULES = SimParams(
    culture_affinity=0.0,
    faith_effect=0.0,
    land_value=0.0,
    barrier_effect=0.0,
    isolation_effect=0.0,
    place_effect=0.0,
    sea_gap_effect=0.0,
    sea_bridge=0.0,
    front_strain=0.0,
    vassal_chance=0.0,
    figure_chance=0.0,
    figure_effect=0.0,
    scar_effect=0.0,
    road_effect=0.0,
)
# The digest of the reference run's decisions: the history with all lore (names, causes, battles,
# and the text that mentions them) stripped. It was taken before lore existed and must never
# change because of it: with the rules that read lore switched off, lore decides nothing.
DECISIONS = "7b5fd3941e6e2714884341c4770904927a3b809f0e25ba12a918da171169b861"


def decisions_digest(events: tuple[Event, ...]) -> str:
    rows = [
        [
            e.kind.value,
            e.time,
            list(e.actors),
            e.region,
            {k: v for k, v in e.payload.items() if k not in LORE_KEYS},
        ]
        for e in events
        if e.kind not in LORE_KINDS  # rulers and cultures are lore too
    ]
    return hashlib.sha256(json.dumps(rows, sort_keys=True).encode()).hexdigest()


def test_lore_never_changes_the_simulations_decisions() -> None:
    assert decisions_digest(reference_run(NO_LORE_RULES).events) == DECISIONS


def test_reference_history_is_pinned() -> None:
    """Any change to engine rules, constants or RNG draw order changes this digest.

    If the change is intentional, run this test, inspect the new history, and update GOLDEN.
    """
    events = reference_run().events
    assert len(events) > 20
    assert digest(events) == GOLDEN


def test_history_is_independent_of_hash_randomization() -> None:
    code = (
        "import sys; sys.path.insert(0, 'tests');"
        "from test_sim_hardening import reference_run, digest;"
        "print(digest(reference_run().events))"
    )
    digests: set[str] = set()
    for hashseed in ("0", "1", "4242"):
        env = {**os.environ, "PYTHONHASHSEED": hashseed}
        out = subprocess.run(  # noqa: S603
            [sys.executable, "-c", code], capture_output=True, text=True, env=env, check=True
        )
        digests.add(out.stdout.strip())
    assert digests == {digest(reference_run().events)}


# ---- reducer numerics and structure ------------------------------------------------------


def test_astronomical_populations_do_not_crash_the_logistic() -> None:
    state = WorldState(make_ctx(peoples=(make_people("a"),)), 0.0)
    state.apply(make_event(K.FOUNDING, ("a",), region=0, population=1e12))
    for t in (0.0, 1e-9, 1.0, 100.0, 1e6):
        value = state.population_at("a", t)
        assert value > 0
        assert value <= 1e12 * (1 + 1e-9)


@pytest.mark.parametrize("population", [0.0, 0.5, 1e12 * 10, float("inf")])
def test_founding_population_is_bounded(population: float) -> None:
    ctx = make_ctx(peoples=(make_people("a"),))
    state = WorldState(ctx, 0.0)
    with pytest.raises((InvalidEventError, ValueError)):
        state.apply(make_event(K.FOUNDING, ("a",), region=0, population=population))


def test_recommitting_at_the_same_time_adds_no_rounding_noise() -> None:
    ctx = make_ctx(peoples=(make_people("a"),))
    state = replay(ctx, (make_event(K.FOUNDING, ("a",), region=0, population=123.456),), 0.0)
    before = state.peoples["a"].population
    for _ in range(5):
        state._commit("a", 0.0)  # pyright: ignore[reportPrivateUsage]
    assert state.peoples["a"].population == before


def test_ownership_changes_commit_growth_at_the_old_capacity() -> None:
    """Growth up to a handover is computed *before* capacity changes (structural invariant)."""
    ctx = make_ctx(peoples=(make_people("a"),))
    state = replay(ctx, (make_event(K.FOUNDING, ("a",), region=0, population=100.0),), 0.0)
    expected = state.population_at("a", 30.0)
    target = sorted(ctx.regions.neighbors_of(0))[0]
    state.now = 30.0
    state._assign(target, "a", 30.0)  # pyright: ignore[reportPrivateUsage]
    assert state.peoples["a"].population == pytest.approx(expected)
    assert state.peoples["a"].as_of == 30.0


def test_copy_is_independent_and_equal() -> None:
    ctx = make_ctx(peoples=(make_people("a"), make_people("b")))
    events = (
        make_event(K.FOUNDING, ("a",), region=0, population=100),
        make_event(K.FOUNDING, ("b",), region=1, population=100),
        make_event(K.WAR_DECLARED, ("a", "b"), time=1.0),
    )
    state = replay(ctx, events, 0.0)
    clone = state.copy()
    assert clone.snapshot() == state.snapshot()
    clone.apply(make_event(K.EXTINCTION, ("b",), time=2.0))
    assert state.is_alive("b")
    assert state.wars
    assert state.owner[1] == "b"
    assert clone.snapshot() != state.snapshot()


# ---- engine validation and edge rules ------------------------------------------------------


def test_simulate_validates_its_inputs() -> None:
    ctx = make_ctx(peoples=(make_people("a"), make_people("b")))
    rng = random.Random(0)
    with pytest.raises(ValueError, match="end must not be before start"):
        simulate(ctx, {"a": 0}, rng=rng, start=5.0, end=1.0)
    with pytest.raises(ValueError, match="unknown people"):
        simulate(ctx, {"ghost": 0}, rng=rng, start=0.0, end=1.0)
    with pytest.raises(ValueError, match="does not exist"):
        simulate(ctx, {"a": 999}, rng=rng, start=0.0, end=1.0)
    with pytest.raises(ValueError, match="share a homeland"):
        simulate(ctx, {"a": 0, "b": 0}, rng=rng, start=0.0, end=1.0)


def test_a_people_dying_mid_war_ends_the_war_and_the_stale_resolution_is_ignored() -> None:
    params = SimParams(min_viable_population=1000.0)
    a, b = (
        make_people("a", belligerence=1.0, martial=1.0),
        make_people("b", belligerence=1.0, martial=1.0),
    )
    ctx = make_ctx(width=24, height=12, target=24, peoples=(a, b), params=params)
    engine = _Engine(ctx, random.Random(0), 0.0, 500.0)
    engine.state.apply(make_event(K.FOUNDING, ("a",), region=0, population=2000))
    engine.state.apply(make_event(K.FOUNDING, ("b",), region=1, population=2000))
    engine.state.apply(make_event(K.WAR_DECLARED, ("a", "b"), time=0.0))
    resolution = _Scheduled(100.0, 1, "resolve", war=pair_key("a", "b"), war_started=0.0)

    engine._act("a", 60.0)  # pyright: ignore[reportPrivateUsage]  # 'a' has shrunk below viable
    assert not engine.state.is_alive("a")
    assert not engine.state.wars
    emitted = len(engine.events)
    engine._resolve(resolution)  # pyright: ignore[reportPrivateUsage]
    assert len(engine.events) == emitted  # nothing happens for a war that already ended


def test_a_people_on_land_too_poor_to_sustain_it_dies_out_without_any_war() -> None:
    cells = np.full((3, 3), int(Terrain.SNOW), dtype=np.uint8)  # one region, capacity ~ 11
    ctx = make_ctx(cells, target=100, peoples=(make_people("a"),))
    assert len(ctx.regions.regions) == 1
    assert ctx.capacity[0] < ctx.params.min_viable_population
    homes = {"a": 0}
    result = simulate(ctx, homes, rng=random.Random(0), start=0.0, end=500.0)
    kinds = [e.kind for e in result.events]
    assert K.EXTINCTION in kinds
    assert K.WAR_DECLARED not in kinds
    assert not result.state.is_alive("a")
    assert all(owner is None for owner in result.state.owner)


def test_conquered_regions_really_change_hands() -> None:
    ctx = make_ctx(
        width=24,
        height=12,
        peoples=(
            make_people("a", belligerence=1.0, martial=1.0, ambition=0.0, seafaring=0.0),
            make_people("b", belligerence=1.0, martial=1.0, ambition=0.0, seafaring=0.0),
        ),
    )
    checked = 0
    for seed in range(15):
        homes = assign_homes(tuple(ctx.peoples.values()), ctx, random.Random(seed))
        result = simulate(ctx, homes, rng=random.Random(seed), start=0.0, end=1500.0)
        for i, e in enumerate(result.events):
            taken = e.payload.get("regions_taken")
            if e.kind != K.WAR_ENDED or not taken:
                continue
            before = replay(ctx, result.events[:i], 0.0)
            after = replay(ctx, result.events[: i + 1], 0.0)
            for region in taken:  # type: ignore[union-attr]
                assert before.owner[region] == e.payload["loser"]
                assert after.owner[region] == e.payload["winner"]
            checked += 1
    assert checked > 5


def test_losers_keep_land_unless_the_rout_is_overwhelming() -> None:
    from test_sim_behavior import duel

    params = SimParams(stalemate_chance=0.0)
    # decisive (p~0.96) but not overwhelming: the loser's 2 regions can't both fall
    for seed in range(150):
        assert taken_count(duel(2500, 400, seed, params=params)) <= 1
    # overwhelming (p>0.99): the victor may take everything
    wiped_out = sum(taken_count(duel(50_000, 400, seed, params=params)) == 2 for seed in range(150))
    assert wiped_out > 0


def test_decisive_wins_take_more_land_than_close_ones() -> None:
    from test_sim_behavior import duel

    params = SimParams(stalemate_chance=0.0)

    def mean_taken(attacker_pop: float) -> float:
        counts = [
            taken_count(duel(attacker_pop, 400, s, params=params, regions_each=6))
            for s in range(150)
        ]
        return sum(counts) / len(counts)

    assert mean_taken(2500) > mean_taken(450)


# ---- placement and project-level behavior ------------------------------------------------------


def islands_ctx(n_peoples: int) -> SimContext:
    cells = np.zeros((40, 100), dtype=np.uint8)
    cells[5:35, 5:60] = int(Terrain.PLAINS)  # big continent
    cells[10:20, 70:80] = int(Terrain.PLAINS)  # small island
    cells[25:33, 85:95] = int(Terrain.PLAINS)  # small island
    peoples = tuple(make_people(f"p{i}") for i in range(n_peoples))
    return make_ctx(cells, target=20, peoples=peoples)


def landmass_counts(ctx: SimContext, homes: dict[str, int]) -> dict[int, int]:
    counts: dict[int, int] = {}
    for region in homes.values():
        lm = ctx.regions.regions[region].landmass
        counts[lm] = counts.get(lm, 0) + 1
    return counts


def test_peoples_are_spread_over_landmasses_in_proportion_to_their_size() -> None:
    ctx = islands_ctx(30)
    homes = assign_homes(tuple(ctx.peoples.values()), ctx, random.Random(2))
    counts = landmass_counts(ctx, homes)
    sizes = {lm: len(ctx.regions.regions_on_landmass(lm)) for lm in counts}
    assert len(counts) == 3  # every landmass gets someone once the continent fills up
    biggest = max(sizes, key=lambda lm: sizes[lm])
    assert counts[biggest] == max(counts.values())
    assert counts[biggest] > sum(counts.values()) / 2
    for lm, n in counts.items():  # roughly proportional: within 2 of the fair share
        assert abs(n - 30 * sizes[lm] / sum(sizes.values())) <= 2


def test_equal_islands_share_peoples_evenly() -> None:
    cells = np.zeros((20, 90), dtype=np.uint8)
    for left in (3, 33, 63):
        cells[3:17, left : left + 24] = int(Terrain.PLAINS)
    peoples = tuple(make_people(f"p{i}") for i in range(9))
    ctx = make_ctx(cells, target=20, peoples=peoples)
    homes = assign_homes(peoples, ctx, random.Random(5))
    assert sorted(landmass_counts(ctx, homes).values()) == [3, 3, 3]


def test_dm_chosen_homes_are_kept_and_count_toward_spreading() -> None:
    ctx = islands_ctx(4)
    chosen = ctx.regions.regions_on_landmass(0)[0].id
    peoples = (
        make_people("p0").__class__(id="p0", name="P0", home_region=chosen),
        *tuple(ctx.peoples.values())[1:],
    )
    homes = assign_homes(peoples, ctx, random.Random(1))
    assert homes["p0"] == chosen
    assert len(set(homes.values())) == 4


def test_assign_homes_is_fast_on_large_maps() -> None:
    cells = np.full((300, 400), int(Terrain.PLAINS), dtype=np.uint8)
    peoples = tuple(make_people(f"p{i}") for i in range(100))
    ctx = make_ctx(cells, target=8, peoples=peoples)
    assert len(ctx.regions.regions) > 10_000
    started = time.perf_counter()
    homes = assign_homes(peoples, ctx, random.Random(0))
    assert time.perf_counter() - started < 5.0
    assert len(set(homes.values())) == 100


def test_generated_homelands_can_be_rerolled_by_clearing_history() -> None:
    base = fill_peoples(project(), 5)
    first = simulate_project(base)
    assert all(p.home_region is None for p in first.peoples)  # still "not chosen by the DM"
    reroll = simulate_project(
        type(first)(
            ProjectConfig(name="t", seed=99, target_cells_per_region=60),
            first.map_bytes,
            first.peoples,
        )
    )
    first_homes = {e.actors[0]: e.region for e in first.events if e.kind == K.FOUNDING}
    new_homes = {e.actors[0]: e.region for e in reroll.events if e.kind == K.FOUNDING}
    assert first_homes != new_homes


def test_simulation_span_is_capped() -> None:
    config = ProjectConfig(name="t", end_year=float(MAX_SPAN_YEARS) + 1)
    huge = fill_peoples(project(config=config), 2)
    with pytest.raises(ProjectError, match="limited to"):
        simulate_project(huge)


def test_fill_peoples_rejects_negative_counts() -> None:
    with pytest.raises(ProjectError, match="negative"):
        fill_peoples(project(), -1)
    assert fill_peoples(project(), 0) == project()


def test_sim_params_round_trip_and_old_files_without_them_still_load(tmp_path: Path) -> None:
    config = ProjectConfig(name="t", sim=SimParams(war_chance=0.5, truce_years=7.0))
    custom = project(config=config)
    save_project(custom, tmp_path / "custom")
    assert load_project(tmp_path / "custom").config.sim == SimParams(
        war_chance=0.5, truce_years=7.0
    )

    save_project(project(), tmp_path / "old")
    path = tmp_path / "old" / "project.json"
    doc = json.loads(path.read_text())
    del doc["config"]["sim"]  # a file written before SimParams existed
    path.write_text(json.dumps(doc))
    assert load_project(tmp_path / "old").config.sim == SimParams()


def test_the_test_map_is_not_degenerate() -> None:
    assert len(map_png()) > 100


# ---- randomized invariants with water on the map ----------------------------------------


@settings(max_examples=40, deadline=None)
@given(
    st.integers(8, 20),
    st.integers(8, 20),
    st.integers(0, 2**32 - 1),
    st.integers(0, 2**32 - 1),
    st.integers(2, 5),
)
def test_invariants_on_worlds_with_water(w: int, h: int, map_seed: int, seed: int, n: int) -> None:
    rng = np.random.default_rng(map_seed)
    cells = rng.integers(0, len(Terrain), size=(h, w), dtype=np.uint8)
    peoples = tuple(
        make_people(f"p{i}", belligerence=0.5 + 0.1 * i, martial=0.5 + 0.1 * i) for i in range(n)
    )
    ctx = make_ctx(cells, target=5, peoples=peoples, splits=True)
    assume(len(ctx.regions.regions) >= n)
    homes = assign_homes(peoples, ctx, random.Random(seed))
    result = simulate(ctx, homes, rng=random.Random(seed), start=0.0, end=300.0)
    check_history(ctx, result, 0.0, 300.0)


def test_a_win_that_takes_no_land_says_so_in_the_log() -> None:
    from test_sim_behavior import duel_events

    params = SimParams(stalemate_chance=0.0)
    texts = [e.text for e in duel_events(600, 500, 3, params=params, regions_each=1)]
    ended = next(t for t in texts if "defeat" in t)
    assert "but take no land. It is sealed by " in ended
    land = [e.text for e in duel_events(50_000, 400, 3, params=params, regions_each=3)]
    assert any("taking {region:" in t for t in land)
