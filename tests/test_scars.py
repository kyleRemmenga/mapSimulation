"""Meteor scars: a time-stamped region trait laid over the terrain (a crater lake, rich ore).

The map, regions and layout never change; a disaster's ``payload.scars`` records every fact, the
reducer folds them into ``WorldState.scars`` and the rules read them only through capacity,
settlement, value and the isolation barrier. ``scar_effect`` 0 leaves no trace.
"""

import random
from dataclasses import replace
from typing import Any, cast

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from cartulary.model import EventKind, SimParams
from cartulary.sim.engine import _Engine, plan_disaster, simulate  # pyright: ignore[reportPrivateUsage]
from cartulary.sim.setup import assign_homes
from cartulary.sim.state import InvalidEventError, Scar, WorldState, replay
from sim_helpers import make_event
from test_sim_disasters import (
    ctx_for,
    disaster,
    engine_for,
    fresh,
    last_disaster,
    populated_engine,
)
from test_sim_engine import check_history

K = EventKind


def lake(*, since: float = 10.0, until: float | None = 100.0, strength: float = 1.0) -> Any:
    return {"kind": "lake", "from": since, "until": until, "strength": strength}


def rich(strength: float = 1.0) -> Any:
    return {"kind": "rich", "from": 10.0, "until": None, "strength": strength}


# ---- reducer --------------------------------------------------------------------------------


def test_a_scar_stands_between_its_start_and_its_end_and_a_null_end_is_for_ever() -> None:
    state = fresh()
    state.apply(disaster(regions=[5, 6], scars={"5": lake(), "6": rich()}))
    assert state.scar_at(5, 10.0) is not None
    assert state.scar_at(5, 99.0) is not None
    assert state.scar_at(5, 100.0) is None  # (expired: lazily, nothing is rewritten)
    assert state.scar_at(5, 9.0) is None  # (not yet)
    scar = state.scar_at(6, 1e9)
    assert scar is not None
    assert scar.kind == "rich"
    assert state.scar_at(7, 50.0) is None


def test_no_scars_means_an_empty_overlay_and_the_old_capacity_exactly() -> None:
    state = fresh()
    before = state.region_capacity(5)
    state.apply(disaster(regions=[5]))
    assert state.scars == {}
    assert state.region_capacity(5) == before


@pytest.mark.parametrize(
    "scars",
    [
        {"7": {"kind": "lake", "from": 10.0, "until": None, "strength": 1.0}},  # not hit
        {"x": {"kind": "lake", "from": 10.0, "until": None, "strength": 1.0}},
        {"5": {"kind": "swamp", "from": 10.0, "until": None, "strength": 1.0}},
        {"5": {"kind": "lake", "from": 10.0, "until": 10.0, "strength": 1.0}},  # ends at once
        {"5": {"kind": "lake", "from": 11.0, "until": None, "strength": 1.0}},  # starts later
        {"5": {"kind": "lake", "from": 10.0, "until": None, "strength": 1.5}},
        {"5": {"kind": "lake", "from": 10.0, "until": None, "strength": -0.1}},
        {"5": {"kind": "lake", "from": 10.0, "until": None}},
        {"5": {"kind": "lake", "from": 10.0, "until": None, "strength": 1.0, "extra": 1}},
        {"5": {"kind": "lake", "from": 10.0, "until": "never", "strength": 1.0}},
        {"5": "lake"},
        [],
    ],
)
def test_a_malformed_scar_is_refused(scars: object) -> None:
    state = fresh()
    with pytest.raises(InvalidEventError):
        state.apply(disaster(regions=[5], scars=scars))
    assert state.scars == {}  # (nothing is half applied)


def test_a_lake_cannot_be_settled_until_it_ends() -> None:
    state = fresh()
    state.apply(disaster(regions=[5], scars={"5": lake(until=100.0)}))
    with pytest.raises(InvalidEventError, match="lake"):
        state.apply(make_event(K.EXPANSION, ("a",), time=50.0, region=5))
    state.apply(make_event(K.EXPANSION, ("a",), time=100.0, region=5))
    assert state.owner[5] == "a"


def test_a_permanent_lake_is_never_settleable() -> None:
    state = fresh()
    state.apply(disaster(regions=[5], scars={"5": lake(until=None)}))
    with pytest.raises(InvalidEventError, match="lake"):
        state.apply(make_event(K.EXPANSION, ("a",), time=1e6, region=5))


def test_a_weak_lake_can_still_be_settled_and_supports_what_is_left() -> None:
    state = fresh()
    state.apply(disaster(regions=[5], scars={"5": lake(strength=0.5)}))
    state.apply(make_event(K.EXPANSION, ("a",), time=20.0, region=5))
    assert state.region_capacity(5) == pytest.approx(state.ctx.capacity[5] * 0.5)


def test_a_lake_supports_next_to_nothing_and_rich_ground_more() -> None:
    state = fresh()
    base = state.ctx.capacity[6]
    state.apply(disaster(regions=[5, 6], scars={"5": lake(), "6": rich()}))
    state.now = 20.0
    assert state.region_capacity(5) == 0.0
    assert state.region_capacity(6) == pytest.approx(base * 1.75)


def test_a_scar_on_land_held_by_a_non_actor_commits_its_growth_first() -> None:
    state = fresh()
    state.apply(make_event(K.EXPANSION, ("b",), time=1.0, region=6))
    grown = state.population_at("b", 10.0)
    state.apply(disaster((), regions=[6], scars={"6": rich()}))
    assert state.peoples["b"].as_of == 10.0
    assert state.peoples["b"].population == pytest.approx(grown)
    assert state.capacity_of("b") > state.ctx.capacity[1] + state.ctx.capacity[6]


def test_a_later_scar_replaces_an_earlier_one_and_the_overlay_replays_exactly() -> None:
    ctx = ctx_for()
    events = (
        make_event(K.FOUNDING, ("a",), region=0, population=500),
        disaster(time=10.0, regions=[5], scars={"5": lake(until=50.0)}),
        disaster(time=60.0, regions=[5, 6], scars={"5": rich(), "6": lake(since=60.0)}),
    )
    state = replay(ctx, events, 0.0)
    scar = state.scar_at(5, 70.0)
    assert scar is not None
    assert scar.kind == "rich"
    assert replay(ctx, events, 0.0).snapshot() == state.snapshot()
    assert state.copy().snapshot() == state.snapshot()


# ---- engine ---------------------------------------------------------------------------------


def meteor(effect: float, seed: int = 0, **params: float) -> tuple[_Engine, Any]:
    engine, start = populated_engine("a", scar_effect=effect, **params)
    engine = _Engine(engine.ctx, random.Random(seed), 0.0, 5000.0)
    engine.state.apply(make_event(K.FOUNDING, ("a",), region=start, population=500))
    engine.strike(10.0, "meteor", start, 0.9)
    return engine, last_disaster(engine)


def test_off_a_meteor_records_no_scars_and_takes_no_fate_draw() -> None:
    engine, event = meteor(0.0)
    assert "scars" not in event.payload
    assert engine.frng.getstate() == random.Random("fate").getstate()
    assert engine.state.scars == {}


def test_on_scars_roll_on_the_fate_stream_only() -> None:
    off, _ = meteor(0.0)
    on, event = meteor(1.0)
    assert on.frng.getstate() != random.Random("fate").getstate()
    assert on.rng.getstate() == off.rng.getstate()
    assert on.drng.getstate() == off.drng.getstate()
    assert on.lrng.getstate() == off.lrng.getstate()
    # (and the rest of the disaster is the very same)
    assert {k: v for k, v in event.payload.items() if k != "scars"} == last_disaster(off).payload


def test_lakes_fill_ruined_regions_and_rich_ore_lies_among_the_regions_hit() -> None:
    seen: set[str] = set()
    for seed in range(12):
        _, event = meteor(1.0, seed)
        scars = event.payload.get("scars", {})
        ruins = event.payload["ruins"]
        hit = set(event.payload["regions"])
        for key, scar in scars.items():
            seen.add(scar["kind"])
            assert int(key) in hit
            if scar["kind"] == "lake":
                assert key in ruins
                assert scar["until"] == pytest.approx(10.0 + SimParams().scar_lake_years)
                assert scar["strength"] == 1.0
            else:
                assert scar["until"] is None
                assert 0.5 <= scar["strength"] <= 1.0
    assert seen == {"lake", "rich"}


def test_a_lake_lasts_for_ever_when_the_lake_years_are_zero() -> None:
    for seed in range(12):
        _, event = meteor(1.0, seed, scar_lake_years=0.0)
        lakes = [s for s in event.payload.get("scars", {}).values() if s["kind"] == "lake"]
        if lakes:
            assert all(s["until"] is None for s in lakes)
            return
    pytest.fail("no lake in twelve meteors")


def test_changing_the_lake_years_later_cannot_change_a_saved_lake() -> None:
    _, event = meteor(1.0, 3)
    ctx_long = ctx_for("a", width=100, height=30, target=30, scar_lake_years=5000.0)
    state = WorldState(ctx_long, 0.0)
    start = len(ctx_long.regions.regions) // 2
    state.apply(make_event(K.FOUNDING, ("a",), region=start, population=500))
    state.apply(replace(event))
    for key, scar in event.payload["scars"].items():
        if scar["kind"] == "lake":
            assert state.scars[int(key)].until == scar["until"]


def test_the_meteor_text_mentions_lakes_and_rich_ground() -> None:
    texts = [meteor(1.0, seed)[1].text.lower() for seed in range(12)]
    assert any("crater lake" in t for t in texts)
    assert any("rich ore" in t for t in texts)
    assert "crater" not in meteor(0.0)[1].text


def test_a_lake_cannot_be_settled_by_the_engine_and_never_enters_its_choices() -> None:
    engine, _ = meteor(1.0, 1)
    lakes = [r for r, s in engine.state.scars.items() if s.kind == "lake"]
    assert lakes
    assert all(not engine._settleable(r, 11.0) for r in lakes)  # pyright: ignore[reportPrivateUsage]
    assert all(r not in engine._free_neighbors("a", 11.0) for r in lakes)  # pyright: ignore[reportPrivateUsage]
    far = max(engine.state.scars[r].until or 0.0 for r in lakes)
    assert any(engine._settleable(r, far + 1.0) for r in lakes)  # pyright: ignore[reportPrivateUsage]


def test_rich_ground_is_more_appealing_and_a_lake_not_at_all() -> None:
    engine, _ = meteor(1.0, 1)
    for r, scar in engine.state.scars.items():
        appeal = engine._appeal(r, 11.0)  # pyright: ignore[reportPrivateUsage]
        if scar.kind == "rich":
            land = engine.ctx.params.land_value  # (value rises too, since land value is on)
            value = engine.ctx.value[r] + land * scar.strength
            assert appeal == pytest.approx(
                engine.ctx.capacity[r] * (1 + 0.75 * scar.strength) * value
            )
        else:
            assert appeal == 0.0


def test_rich_ground_is_worth_more_only_when_land_value_is_on() -> None:
    on, _ = meteor(1.0, 1, land_value=0.5)
    off, _ = meteor(1.0, 1, land_value=0.0)
    rich_region = next(r for r, s in on.state.scars.items() if s.kind == "rich")
    assert on._value(rich_region) > on.ctx.value[rich_region]  # pyright: ignore[reportPrivateUsage]
    assert off._value(rich_region) == off.ctx.value[rich_region] == 1.0  # pyright: ignore[reportPrivateUsage]


def test_a_standing_scar_hardens_the_borders_into_it_without_touching_the_map() -> None:
    engine, _ = meteor(1.0, 1)
    regions = engine.ctx.regions
    state = engine.state
    for r in state.scars:
        for n in sorted(regions.neighbors[r]):
            expected = max(
                regions.barrier(r, n), state.scar_barrier(r, 11.0), state.scar_barrier(n, 11.0)
            )
            assert engine._barrier(r, n) == expected  # pyright: ignore[reportPrivateUsage]
            if state.scars[r].kind == "lake":
                assert expected == 1.0
    quiet = engine_for(engine.ctx)
    assert quiet._barrier(0, 1) == regions.barrier(0, 1)  # pyright: ignore[reportPrivateUsage]


def test_a_realm_split_by_a_lake_scar_is_two_pieces() -> None:
    ctx = ctx_for("a", width=60, height=10, target=40)
    engine = engine_for(ctx)
    n = len(ctx.regions.regions)
    line = sorted(range(n))
    held = [line[0]]
    for r in line[1:]:
        if ctx.regions.neighbors[r] & set(held):
            held.append(r)
        if len(held) == 3:
            break
    engine.state.apply(make_event(K.FOUNDING, ("a",), region=held[0], population=500))
    for r in held[1:]:
        engine.state.apply(make_event(K.EXPANSION, ("a",), region=r))
    assert len(engine._holding_pieces(sorted(held))) == 1  # pyright: ignore[reportPrivateUsage]
    middle = held[1]
    engine.state.scars[middle] = Scar("dead", 0.0, None, 1.0)
    pieces = engine._holding_pieces(sorted(held))  # pyright: ignore[reportPrivateUsage]
    assert len(pieces) >= 2


def test_the_dms_hand_gives_a_meteor_deterministic_scars_only_when_on() -> None:
    engine, start = populated_engine("a", scar_effect=1.0)
    plan = plan_disaster(engine.ctx, engine.state, 10.0, "meteor", start, 0.9)
    again = plan_disaster(engine.ctx, engine.state, 10.0, "meteor", start, 0.9)
    assert plan.payload == again.payload
    scars = cast("dict[str, dict[str, Any]]", plan.payload.get("scars"))
    assert scars  # (the nearest ruined regions become lakes, the nearest others rich)
    assert {scar["kind"] for scar in scars.values()} <= {"lake", "rich"}
    state = WorldState(engine.ctx, 0.0)
    state.apply(make_event(K.FOUNDING, ("a",), region=start, population=500))
    state.apply(make_event(K.DISASTER, plan.actors, time=10.0, region=plan.region, **plan.payload))
    assert set(state.scars) == {int(k) for k in scars}
    off, start = populated_engine("a", scar_effect=0.0)
    assert "scars" not in plan_disaster(off.ctx, off.state, 10.0, "meteor", start, 0.9).payload


# ---- whole histories ------------------------------------------------------------------------


def run(seed: int, effect: float) -> Any:
    ctx = ctx_for("abcd", width=60, height=30, target=40)
    params = replace(
        ctx.params,
        scar_effect=effect,
        cataclysm_chance=0.5,
        disaster_rate=20.0,
    )
    ctx = type(ctx)(ctx.regions, ctx.peoples, params)
    homes = assign_homes(tuple(ctx.peoples.values()), ctx, random.Random(seed))
    return ctx, simulate(ctx, homes, rng=random.Random(seed), start=0.0, end=800.0)


@settings(max_examples=12, deadline=None)
@given(st.integers(0, 10_000))
def test_a_history_with_scars_replays_exactly(seed: int) -> None:
    ctx, result = run(seed, 1.0)
    check_history(ctx, result, 0.0, 800.0)
    assert replay(ctx, result.events, 0.0).scars == result.state.scars


def test_scars_appear_in_a_busy_history_and_none_when_off() -> None:
    _, on = run(1, 1.0)
    assert any("scars" in e.payload for e in on.events)
    assert on.state.scars
    _, off = run(1, 0.0)
    assert not any("scars" in e.payload for e in off.events)
    assert off.state.scars == {}
