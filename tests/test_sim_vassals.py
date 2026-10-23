"""Vassalage: a defeated people bows to the victor instead of losing land, pays tribute, answers
its suzerain's calls to war and may break free (revolt, or release after a while)."""

import random

import pytest
from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st

from mapsimulation.model import Event, EventKind, SimParams
from mapsimulation.sim.engine import (
    SimResult,
    _Engine,  # pyright: ignore[reportPrivateUsage]
    _Scheduled,  # pyright: ignore[reportPrivateUsage]
    simulate,
)
from mapsimulation.sim.setup import assign_homes
from mapsimulation.sim.state import MAX_VASSALS, InvalidEventError, SimContext, WorldState, pair_key
from sim_helpers import make_ctx, make_event, make_event_with, make_people, replay
from test_sim_diplomacy import engine_for, found
from test_sim_engine import check_history

K = EventKind


def lineup(count: int = 3, **params: float) -> SimContext:
    """``count`` peoples in a row (a, b, c, ...), all within reach of their neighbours."""
    ids = "abcdefg"[:count]
    peoples = tuple(make_people(pid, belligerence=1.0, honor=0.5) for pid in ids)
    return make_ctx(
        width=10 * count,
        height=10,
        target=40,
        peoples=peoples,
        params=SimParams(**params),  # type: ignore[arg-type]  # (float knobs only in these tests)
        vassals=True,
    )


def homes(ctx: SimContext) -> dict[str, int]:
    order = [r.id for r in sorted(ctx.regions.regions, key=lambda r: r.centroid[0])]
    return dict(zip(sorted(ctx.peoples), order, strict=False))


def world(count: int = 3, **params: float) -> WorldState:
    ctx = lineup(count, **params)
    state = WorldState(ctx, 0.0)
    found(state, **homes(ctx))
    return state


def submit(suzerain: str, vassal: str, time: float = 1.0) -> Event:
    return make_event(K.VASSAL, (suzerain, vassal), time=time, action="submit")


def release(suzerain: str, vassal: str, time: float = 2.0) -> Event:
    return make_event(K.VASSAL, (suzerain, vassal), time=time, action="release")


# ---- reducer ---------------------------------------------------------------------------------


def test_a_submission_makes_a_vassal_and_a_release_ends_it() -> None:
    state = world()
    state.apply(submit("a", "b"))
    assert state.suzerain_of("b") == "a"
    assert state.vassals_of("a") == ["b"]
    assert state.suzerain_of("a") is None
    state.apply(release("a", "b"))
    assert state.vassals == {}


def test_tribute_moves_a_share_of_the_vassals_capacity_to_its_suzerain() -> None:
    state = world(tribute_share=0.2)
    a, b = state.capacity_of("a"), state.capacity_of("b")
    state.apply(submit("a", "b"))
    assert state.capacity_of("b") == pytest.approx(0.8 * b)
    assert state.capacity_of("a") == pytest.approx(a + 0.2 * b)
    state.apply(release("a", "b"))
    assert (state.capacity_of("a"), state.capacity_of("b")) == (a, b)


def test_growth_up_to_the_submission_uses_the_old_capacity() -> None:
    state = world()
    expected_a = state.population_at("a", 30.0)
    expected_b = state.population_at("b", 30.0)
    state.apply(submit("a", "b", time=30.0))
    assert state.peoples["a"].as_of == state.peoples["b"].as_of == 30.0
    assert state.peoples["a"].population == pytest.approx(expected_a)
    assert state.peoples["b"].population == pytest.approx(expected_b)


def test_land_changes_of_a_vassal_commit_its_suzerain_first() -> None:
    """The suzerain's tribute follows the vassal's land, so its growth is folded in beforehand."""
    state = world()
    state.apply(submit("a", "b"))
    free = next(r for r in range(len(state.owner)) if state.owner[r] is None)
    state.apply(make_event(K.EXPANSION, ("b",), time=40.0, region=free))
    assert state.peoples["a"].as_of == 40.0


@pytest.mark.parametrize(
    ("setup", "event", "match"),
    [
        ([("a", "b")], ("c", "b"), "already serves"),
        ([("a", "b")], ("b", "c"), "itself a vassal"),
        ([("b", "c")], ("a", "b"), "vassals of its own"),
    ],
)
def test_vassalage_rules(setup: list[tuple[str, str]], event: tuple[str, str], match: str) -> None:
    state = world()
    for pair in setup:
        state.apply(submit(*pair))
    with pytest.raises(InvalidEventError, match=match):
        state.apply(submit(*event, time=3.0))


def test_a_suzerain_holds_only_so_many_vassals() -> None:
    state = world(MAX_VASSALS + 2)
    for vassal in "bcd"[:MAX_VASSALS]:
        state.apply(submit("a", vassal))
    with pytest.raises(InvalidEventError, match="already holds"):
        state.apply(submit("a", "e", time=3.0))


def test_a_pair_at_war_or_allied_cannot_become_suzerain_and_vassal() -> None:
    state = world()
    state.apply(make_event(K.WAR_DECLARED, ("a", "b"), time=1.0))
    with pytest.raises(InvalidEventError, match="at war"):
        state.apply(submit("a", "b"))
    state.apply(make_event(K.ALLIANCE, ("a", "c"), time=1.0))
    with pytest.raises(InvalidEventError, match="allied"):
        state.apply(submit("a", "c"))


def test_a_suzerain_and_its_vassal_cannot_fight_or_ally_until_released() -> None:
    state = world()
    state.apply(submit("a", "b"))
    with pytest.raises(InvalidEventError, match="release the vassal"):
        state.apply(make_event(K.WAR_DECLARED, ("b", "a"), time=2.0))
    with pytest.raises(InvalidEventError, match="cannot ally"):
        state.apply(make_event(K.ALLIANCE, ("a", "b"), time=2.0))
    state.apply(release("a", "b"))
    state.apply(make_event(K.WAR_DECLARED, ("b", "a"), time=2.0))


def test_a_release_must_name_the_real_suzerain_and_a_known_action() -> None:
    state = world()
    state.apply(submit("a", "b"))
    with pytest.raises(InvalidEventError, match="not a vassal of"):
        state.apply(release("c", "b"))
    with pytest.raises(InvalidEventError, match="action must be"):
        state.apply(make_event(K.VASSAL, ("a", "b"), time=2.0, action="pardon"))
    with pytest.raises(InvalidEventError, match="reason must be text"):
        state.apply(make_event(K.VASSAL, ("a", "b"), time=2.0, action="release", reason=3))
    with pytest.raises(InvalidEventError, match="exactly 2"):
        state.apply(make_event_with(K.VASSAL, ("a",), 2.0, {"action": "submit"}))


def test_the_dead_cannot_submit() -> None:
    state = world()
    state.apply(make_event(K.EXTINCTION, ("b",), time=1.0))
    with pytest.raises(InvalidEventError, match="not a living people"):
        state.apply(submit("a", "b", time=2.0))


def test_the_death_of_either_side_ends_the_tie() -> None:
    state = world(4)
    state.apply(submit("a", "b"))
    state.apply(submit("c", "d"))
    state.apply(make_event(K.EXTINCTION, ("a",), time=5.0))  # the suzerain
    state.apply(make_event(K.EXTINCTION, ("d",), time=6.0))  # the vassal
    assert state.vassals == {}
    assert state.is_alive("b")
    assert state.peoples["b"].as_of == 5.0  # (grown at the tribute-paying capacity until then)


def test_replaying_vassal_events_gives_the_same_state() -> None:
    ctx = lineup()
    events = (
        *(make_event(K.FOUNDING, (p,), region=r, population=500) for p, r in homes(ctx).items()),
        submit("a", "b"),
        release("a", "b", time=9.0),
        submit("c", "b", time=10.0),
    )
    first = replay(ctx, events)
    assert first.snapshot() == replay(ctx, events).snapshot()
    assert first.snapshot() != replay(ctx, events[:-1]).snapshot()


def test_a_copy_keeps_its_own_vassals() -> None:
    state = world()
    state.apply(submit("a", "b"))
    clone = state.copy()
    clone.apply(release("a", "b"))
    assert state.vassals
    assert not clone.vassals


# ---- engine ----------------------------------------------------------------------------------


def two_at_war(**params: float) -> _Engine:
    ctx = lineup(2, stalemate_chance=0.0, **params)
    engine = engine_for(ctx, 3)
    found(engine.state, **homes(ctx))
    engine.state.apply(make_event(K.WAR_DECLARED, ("a", "b"), time=1.0))
    return engine


def end_war(engine: _Engine) -> None:
    engine._resolve(  # pyright: ignore[reportPrivateUsage]
        _Scheduled(5.0, 0, "resolve", war=pair_key("a", "b"), war_started=1.0)
    )


def test_a_victor_may_bind_the_loser_instead_of_taking_land() -> None:
    engine = two_at_war(vassal_chance=1.0)
    end_war(engine)
    ended = next(e for e in engine.events if e.kind == K.WAR_ENDED)
    assert ended.payload["regions_taken"] == []
    winner, loser = ended.payload["winner"], ended.payload["loser"]
    bowed = next(e for e in engine.events if e.kind == K.VASSAL)
    assert bowed.actors == (winner, loser)
    assert bowed.payload["action"] == "submit"
    assert engine.state.suzerain_of(str(loser)) == winner
    assert len(engine.state.regions_of[str(loser)]) == 1  # (it kept its land)
    assert any(item.kind == "vassal_lapse" for item in engine.queue)


def test_with_vassals_off_a_victor_takes_land_as_before() -> None:
    engine = two_at_war(vassal_chance=0.0)
    end_war(engine)
    assert not [e for e in engine.events if e.kind == K.VASSAL]
    assert engine.state.vassals == {}


def test_a_rout_never_turns_to_vassalage() -> None:
    engine = two_at_war(vassal_chance=1.0, min_viable_population=0.001)
    engine.state.peoples["b"].population = 0.01  # (a hopeless fight: the win is overwhelming)
    engine.state.peoples["b"].as_of = 1.0
    end_war(engine)
    assert not [e for e in engine.events if e.kind == K.VASSAL]
    assert engine.state.vassals == {}


def test_nobody_binds_a_people_that_already_has_a_master() -> None:
    engine = two_at_war(vassal_chance=1.0)
    assert engine._may_vassalize("a", "b")  # pyright: ignore[reportPrivateUsage]
    engine.state.vassals["b"] = ("a", 0.0)
    assert not engine._may_vassalize("a", "b")  # pyright: ignore[reportPrivateUsage]


def test_a_revolt_frees_the_vassal_and_opens_a_war_it_starts() -> None:
    ctx = lineup(2, revolt_chance=1.0)
    engine = engine_for(ctx, 1)
    found(engine.state, **homes(ctx))
    engine.state.apply(submit("a", "b"))
    for _ in range(200):
        if engine._try_revolt("b", 3.0):  # pyright: ignore[reportPrivateUsage]
            break
    release_event, war = engine.events[-2:]
    assert (release_event.kind, release_event.payload["reason"]) == (K.VASSAL, "revolt")
    assert (war.kind, war.actors) == (K.WAR_DECLARED, ("b", "a"))
    assert war.payload["cause"] == "rebellion"
    assert engine.state.vassals == {}
    assert pair_key("a", "b") in engine.state.wars


def test_only_a_vassal_can_revolt_and_it_takes_no_draw_otherwise() -> None:
    ctx = lineup(2, revolt_chance=1.0)
    engine = engine_for(ctx, 1)
    found(engine.state, **homes(ctx))
    before = engine.rng.getstate()
    assert not engine._try_revolt("b", 3.0)  # pyright: ignore[reportPrivateUsage]
    assert engine.rng.getstate() == before
    engine.state.apply(submit("a", "b"))
    off = engine_for(lineup(2, revolt_chance=0.0), 1)
    found(off.state, **homes(lineup(2)))
    off.state.apply(submit("a", "b"))
    state = off.rng.getstate()
    assert not off._try_revolt("b", 3.0)  # pyright: ignore[reportPrivateUsage]
    assert off.rng.getstate() == state


def test_a_lapse_frees_a_vassal_but_ignores_a_stale_one() -> None:
    ctx = lineup(2)
    engine = engine_for(ctx, 1)
    found(engine.state, **homes(ctx))
    engine.state.apply(submit("a", "b", time=1.0))
    pair = pair_key("a", "b")
    stale = _Scheduled(50.0, 0, "vassal_lapse", people="b", war=pair, war_started=0.5)
    engine._vassal_lapse(stale)  # pyright: ignore[reportPrivateUsage]
    assert engine.state.vassals
    fresh = _Scheduled(50.0, 0, "vassal_lapse", people="b", war=pair, war_started=1.0)
    engine._vassal_lapse(fresh)  # pyright: ignore[reportPrivateUsage]
    assert engine.state.vassals == {}
    assert engine.events[-1].payload["reason"] == "freed"
    engine._vassal_lapse(fresh)  # pyright: ignore[reportPrivateUsage]
    assert len(engine.events) == 1  # (already free: nothing more)


def test_a_vassal_answers_its_suzerains_call_and_a_suzerain_defends_its_vassal(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr("mapsimulation.sim.engine._VASSAL_CALL", 1.0)
    ctx = lineup(3, intervention_chance=1.0)
    engine = engine_for(ctx, 1)
    found(engine.state, **homes(ctx))
    engine.state.apply(submit("a", "b"))
    engine.state.apply(make_event(K.WAR_DECLARED, ("c", "a"), time=2.0))
    engine._call_allies("c", "a", 2.0)  # pyright: ignore[reportPrivateUsage]
    assert pair_key("b", "c") in engine.state.wars  # the vassal fights for its suzerain
    engine = engine_for(ctx, 1)
    found(engine.state, **homes(ctx))
    engine.state.apply(submit("a", "b"))
    engine.state.apply(make_event(K.WAR_DECLARED, ("c", "b"), time=2.0))
    engine._call_allies("c", "b", 2.0)  # pyright: ignore[reportPrivateUsage]
    assert pair_key("a", "c") in engine.state.wars  # the suzerain defends its vassal


def test_a_vassal_picks_no_wars_and_is_nobodys_target_among_its_own_overlords() -> None:
    ctx = lineup(3)
    engine = engine_for(ctx, 1)
    found(engine.state, **homes(ctx))
    engine.state.apply(submit("b", "a"))
    assert engine._rival_peoples("a", 5.0) == {}  # pyright: ignore[reportPrivateUsage]
    assert "a" not in engine._rival_peoples("b", 5.0)  # pyright: ignore[reportPrivateUsage]
    assert "a" in engine._rival_peoples("c", 5.0)  # pyright: ignore[reportPrivateUsage]


def test_no_alliance_is_offered_between_a_suzerain_and_its_vassal() -> None:
    ctx = lineup(2, alliance_chance=1.0)
    engine = engine_for(ctx, 1)
    found(engine.state, **homes(ctx))
    engine.state.apply(submit("a", "b"))
    for _ in range(30):
        assert not engine._try_alliance("a", 5.0)  # pyright: ignore[reportPrivateUsage]


def test_a_pinned_war_between_a_pair_releases_the_vassal_first() -> None:
    ctx = lineup(2)
    state = WorldState(ctx, 0.0)
    found(state, **homes(ctx))
    state.apply(submit("a", "b"))
    engine = _Engine(ctx, random.Random(1), 0.0, 100.0)
    pinned = make_event(K.WAR_DECLARED, ("b", "a"), time=5.0)
    result = engine.resume(state, from_time=2.0, reserved_ids={pinned.id}, forced=[pinned])
    shown = [
        (e.kind, e.payload.get("reason"))
        for e in result.events
        if e.kind in (K.VASSAL, K.WAR_DECLARED)
    ]
    assert shown[:2] == [(K.VASSAL, "war"), (K.WAR_DECLARED, None)]
    assert not [e for e in result.events if e.payload.get("warning")]


def test_a_pinned_submission_is_kept_and_later_freed() -> None:
    ctx = lineup(2, vassal_years=5.0)
    state = WorldState(ctx, 0.0)
    found(state, **homes(ctx))
    engine = _Engine(ctx, random.Random(1), 0.0, 200.0)
    pinned = submit("a", "b", time=5.0)
    result = engine.resume(
        state,
        from_time=2.0,
        reserved_ids={pinned.id},
        forced=[pinned],
    )
    vassal_events = [e for e in result.events if e.kind == K.VASSAL]
    assert vassal_events[0].id == pinned.id
    assert any(e.payload["action"] == "release" for e in vassal_events)


def test_resuming_schedules_the_end_of_an_existing_vassalage() -> None:
    ctx = lineup(2, vassal_years=5.0, action_interval=1000.0, disaster_rate=0.0)
    state = WorldState(ctx, 0.0)
    found(state, **homes(ctx))
    state.apply(submit("a", "b"))
    result = _Engine(ctx, random.Random(1), 0.0, 400.0).resume(
        state, from_time=2.0, reserved_ids=set(), forced=[]
    )
    assert any(e.kind == K.VASSAL and e.payload["reason"] == "freed" for e in result.events)


# ---- whole histories -------------------------------------------------------------------------


def busy(seed: int, count: int = 6) -> tuple[SimContext, SimResult]:
    peoples = tuple(
        make_people(f"p{i}", belligerence=0.4 + 0.1 * (i % 5), martial=0.3 + 0.1 * (i % 5))
        for i in range(count)
    )
    ctx = make_ctx(
        width=40, height=30, target=40, peoples=peoples, disasters=True, splits=True, vassals=True
    )
    homes_ = assign_homes(peoples, ctx, random.Random(seed))
    return ctx, simulate(ctx, homes_, rng=random.Random(seed), start=0.0, end=1000.0)


@given(seed=st.integers(0, 10_000))
@settings(max_examples=6, deadline=None, suppress_health_check=[HealthCheck.too_slow])
def test_histories_with_vassals_keep_every_invariant(seed: int) -> None:
    ctx, result = busy(seed)
    check_history(ctx, result, 0.0, 1000.0)


def test_vassalage_does_occur_and_ends_in_a_busy_world() -> None:
    submitted = released = 0
    for seed in range(6):
        _, result = busy(seed)
        events = result.events
        submitted += sum(
            1 for e in events if e.kind == K.VASSAL and e.payload["action"] == "submit"
        )
        released += sum(
            1 for e in events if e.kind == K.VASSAL and e.payload["action"] == "release"
        )
    assert submitted > 0
    assert released > 0


def test_the_engine_leaves_a_pair_to_a_pinned_alliance_or_submission_or_release() -> None:
    engine = two_at_war(vassal_chance=1.0)
    engine.pending["alliance"].add(pair_key("a", "b"))
    assert not engine._may_vassalize("a", "b")  # pyright: ignore[reportPrivateUsage]
    engine.pending["alliance"].clear()
    engine.pending["vassal"].add(pair_key("b", "c"))  # (a pinned submission naming the loser)
    assert not engine._may_vassalize("a", "b")  # pyright: ignore[reportPrivateUsage]
    engine.pending["vassal"].clear()
    assert engine._may_vassalize("a", "b")  # pyright: ignore[reportPrivateUsage]
    assert engine.state.wars  # (asking never touches the live state)


def test_a_pinned_release_keeps_the_engine_from_a_revolt_or_a_lapse() -> None:
    ctx = lineup(2, revolt_chance=1.0)
    engine = engine_for(ctx, 1)
    found(engine.state, **homes(ctx))
    engine.state.apply(submit("a", "b"))
    engine.pending["vassal_end"].add(pair_key("a", "b"))
    assert not engine._try_revolt("b", 3.0)  # pyright: ignore[reportPrivateUsage]


def test_a_pinned_release_that_cannot_happen_reschedules_the_end_of_the_vassalage() -> None:
    ctx = lineup(3)
    state = WorldState(ctx, 0.0)
    found(state, **homes(ctx))
    state.apply(submit("a", "b"))
    engine = _Engine(ctx, random.Random(1), 0.0, 400.0)
    wrong = release("c", "b", time=5.0)  # (b serves a, not c: the reducer refuses it)
    result = engine.resume(state, from_time=2.0, reserved_ids={wrong.id}, forced=[wrong])
    assert any(e.payload.get("warning") == "skipped_pinned_event" for e in result.events)
    assert any(e.kind == K.VASSAL and e.payload.get("reason") == "freed" for e in result.events)


def test_the_engines_lapse_waits_for_a_pinned_release() -> None:
    ctx = lineup(2)
    engine = engine_for(ctx, 1)
    found(engine.state, **homes(ctx))
    engine.state.apply(submit("a", "b", time=1.0))
    pair = pair_key("a", "b")
    engine.pending["vassal_end"].add(pair)
    due = _Scheduled(50.0, 0, "vassal_lapse", people="b", war=pair, war_started=1.0)
    engine._vassal_lapse(due)  # pyright: ignore[reportPrivateUsage]
    assert engine.state.vassals
