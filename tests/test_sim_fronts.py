"""Fighting on several fronts: a people at war may take on another, at a cost to both."""

import random

import pytest

from mapsimulation.model import EventKind, SimParams
from mapsimulation.sim.engine import _Engine, simulate  # pyright: ignore[reportPrivateUsage]
from mapsimulation.sim.setup import assign_homes
from mapsimulation.sim.state import pair_key
from sim_helpers import make_ctx, make_event, make_people
from test_sim_diplomacy import engine_for, found
from test_sim_engine import check_history

K = EventKind


def setup(strain: float, seed: int = 0, count: int = 4) -> _Engine:
    """``count`` peoples in a row, a-b-c-..., all in contact, with a at war with b."""
    ctx = make_ctx(
        width=40,
        height=10,
        target=40,
        peoples=tuple(make_people(pid, belligerence=1.0) for pid in "abcdef"[:count]),
        params=SimParams(front_strain=strain, war_chance=1.0, intervention_chance=1.0),
    )
    order = [r.id for r in sorted(ctx.regions.regions, key=lambda r: r.centroid[0])]
    engine = engine_for(ctx, seed)
    found(engine.state, **dict(zip("abcdef"[:count], order, strict=False)))
    engine.state.apply(make_event(K.WAR_DECLARED, ("a", "b"), time=1.0))
    return engine


def test_with_fronts_off_a_people_at_war_is_left_alone() -> None:
    engine = setup(0.0)
    assert "a" not in engine._rival_peoples("c", 5.0)  # pyright: ignore[reportPrivateUsage]
    assert "b" not in engine._rival_peoples("d", 5.0)  # pyright: ignore[reportPrivateUsage]
    before = len(engine.events)
    for _ in range(50):
        engine._maybe_open_front("a", 5.0)  # pyright: ignore[reportPrivateUsage]
    assert len(engine.events) == before


def test_with_fronts_on_a_people_at_war_can_be_attacked() -> None:
    engine = setup(0.5)
    assert "a" in engine._rival_peoples("c", 5.0)  # pyright: ignore[reportPrivateUsage]
    assert "b" not in engine._rival_peoples("a", 5.0)  # (already at war with each other)  # pyright: ignore[reportPrivateUsage]


def test_a_people_at_war_may_open_a_second_front() -> None:
    engine = setup(0.5)
    for _ in range(40):
        engine._maybe_open_front("a", 5.0)  # pyright: ignore[reportPrivateUsage]
    assert sum(1 for k in engine.state.wars if "a" in k) >= 2


def test_no_people_fights_more_than_three_wars_at_once() -> None:
    engine = setup(0.1, count=6)
    for _ in range(600):
        for pid in "abcdef":
            engine._maybe_open_front(pid, 5.0)  # pyright: ignore[reportPrivateUsage]
    fronts = [engine._fronts(pid) for pid in "abcdef"]  # pyright: ignore[reportPrivateUsage]
    assert max(fronts) == 3  # (the cap is reached, and never passed)


def test_an_ally_already_on_three_fronts_is_not_called_in() -> None:
    engine = setup(0.5, count=6)
    engine.state.apply(make_event(K.WAR_DECLARED, ("c", "d"), time=1.0))
    engine.state.apply(make_event(K.WAR_DECLARED, ("c", "e"), time=1.0))
    engine.state.apply(make_event(K.WAR_DECLARED, ("c", "f"), time=1.0))
    engine.state.apply(make_event(K.ALLIANCE, ("b", "c"), time=1.5))
    engine._call_allies("a", "b", 2.0)  # pyright: ignore[reportPrivateUsage]
    assert pair_key("a", "c") not in engine.state.wars


def test_opening_no_front_takes_no_random_draw_when_off() -> None:
    engine = setup(0.0)
    state = engine.rng.getstate()
    engine._maybe_open_front("a", 5.0)  # pyright: ignore[reportPrivateUsage]
    assert engine.rng.getstate() == state


@pytest.mark.parametrize("strain", [0.0, 0.5, 1.0])
def test_whole_histories_with_fronts_replay_exactly(strain: float) -> None:
    for seed in range(3):
        peoples = tuple(make_people(f"p{i}", belligerence=0.9, martial=0.5) for i in range(6))
        ctx = make_ctx(
            width=40,
            height=30,
            target=40,
            peoples=peoples,
            disasters=True,
            params=SimParams(front_strain=strain, war_chance=1.0),
        )
        homes = assign_homes(peoples, ctx, random.Random(seed))
        result = simulate(ctx, homes, rng=random.Random(seed), start=0.0, end=600.0)
        check_history(ctx, result, 0.0, 600.0)


def test_each_extra_front_divides_a_peoples_strength() -> None:
    engine = setup(0.5)
    one = engine._strength("a", 5.0, defending=False)  # pyright: ignore[reportPrivateUsage]
    engine.state.apply(make_event(K.WAR_DECLARED, ("a", "c"), time=2.0))
    two = engine._strength("a", 5.0, defending=False)  # pyright: ignore[reportPrivateUsage]
    assert two == pytest.approx(one / 1.5)
    engine.state.apply(make_event(K.WAR_DECLARED, ("a", "d"), time=3.0))
    three = engine._strength("a", 5.0, defending=False)  # pyright: ignore[reportPrivateUsage]
    assert three == pytest.approx(one / 2.0)


def test_with_fronts_off_strength_does_not_depend_on_other_wars() -> None:
    engine = setup(0.0)
    one = engine._strength("a", 5.0, defending=False)  # pyright: ignore[reportPrivateUsage]
    engine.state.apply(make_event(K.WAR_DECLARED, ("a", "c"), time=2.0))
    assert engine._strength("a", 5.0, defending=False) == one  # pyright: ignore[reportPrivateUsage]
    assert pair_key("a", "c") in engine.state.wars
