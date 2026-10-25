"""Dead zones: the DM paints land that is hard to live on, from a year, and the future follows.

A ``zone`` event lays ``dead`` scars (the scars overlay) over regions; the map, regions and layout
never change. The DM's order acts whatever ``scar_effect`` is and draws nothing.
"""

import functools
import itertools
import random
from dataclasses import replace
from typing import Any

import numpy as np
import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from cartulary.edit import delete_event, edit_event, insert_event, new_event_id, reroll
from cartulary.hand import world_at
from cartulary.mapgrid import Terrain
from cartulary.model import Event, EventKind, ProjectConfig, SimParams
from cartulary.project import Project, ProjectError, region_ids
from cartulary.sim.engine import _Engine, simulate  # pyright: ignore[reportPrivateUsage]
from cartulary.sim.run import fill_peoples, simulate_project
from cartulary.sim.setup import assign_homes
from cartulary.sim.state import InvalidEventError, Scar, WorldState, replay
from cartulary.zones import (
    flat_indices,
    regions_under,
    zone_event,
    zone_text,
)
from sim_helpers import make_ctx, make_event, make_people
from test_edit import QUIET
from test_sim_disasters import ctx_for, fresh
from test_sim_engine import check_history
from test_sim_setup_run import project

K = EventKind
_ids = itertools.count(1)


def zone(
    action: str = "paint",
    regions: list[int] | None = None,
    *,
    time: float = 10.0,
    strength: float = 1.0,
    until: float | None = None,
    region: int | None = -1,
    label: Any = None,
    **extra: Any,
) -> Event:
    chosen = [5] if regions is None else regions
    payload: dict[str, Any] = {"action": action, "regions": chosen, **extra}
    if action == "paint":
        payload.update(strength=strength, until=until)
    if label is not None:
        payload["label"] = label
    return Event(
        id=f"z{next(_ids)}",
        time=time,
        kind=K.ZONE,
        region=chosen[0] if region == -1 and chosen else region,
        payload=payload,
    )


# ---- reducer --------------------------------------------------------------------------------


def test_a_paint_lays_a_dead_scar_from_its_time_and_a_null_end_is_for_ever() -> None:
    state = fresh()
    state.apply(zone(regions=[5, 6], strength=0.6))
    scar = state.scar_at(5, 10.0)
    assert scar == Scar("dead", 10.0, None, 0.6)
    assert state.scar_at(6, 1e9) is not None
    assert state.scar_at(5, 9.9) is None  # (not before its year)
    assert state.scar_at(7, 50.0) is None


def test_a_zone_that_ends_stops_standing_at_its_end_year() -> None:
    state = fresh()
    state.apply(zone(until=60.0))
    assert state.scar_at(5, 59.0) is not None
    assert state.scar_at(5, 60.0) is None


def test_strength_scales_capacity_from_full_to_nothing() -> None:
    state = fresh()
    base = state.ctx.capacity[5]
    state.apply(zone("paint", [5], strength=0.25))
    state.now = 20.0
    assert state.region_capacity(5) == pytest.approx(base * (1 - 0.95 * 0.25))
    state.apply(zone("paint", [5], time=30.0, strength=1.0))
    assert state.region_capacity(5) == pytest.approx(base * 0.05)


def test_a_strong_zone_cannot_be_settled_a_weak_one_can() -> None:
    state = fresh()
    state.apply(zone("paint", [5, 6], strength=0.9))
    with pytest.raises(InvalidEventError, match=r"lake|zone|settle|found"):
        state.apply(make_event(K.EXPANSION, ("a",), time=50.0, region=5))
    weak = fresh()
    weak.apply(zone("paint", [5], strength=0.5))
    weak.apply(make_event(K.EXPANSION, ("a",), time=20.0, region=5))
    assert weak.owner[5] == "a"
    assert weak.region_capacity(5) == pytest.approx(weak.ctx.capacity[5] * (1 - 0.95 * 0.5))


def test_a_zone_ending_makes_the_land_settleable_again() -> None:
    state = fresh()
    state.apply(zone("paint", [5], strength=1.0, until=100.0))
    state.apply(make_event(K.EXPANSION, ("a",), time=100.0, region=5))
    assert state.owner[5] == "a"


def test_clear_ends_the_dead_scars_standing_there_and_leaves_other_scars() -> None:
    state = fresh()
    state.apply(zone("paint", [5, 6], strength=0.7))
    lake = {"kind": "lake", "from": 15.0, "until": None, "strength": 1.0}
    state.apply(
        make_event(
            K.DISASTER,
            ("a",),
            time=15.0,
            region=7,
            type="flood",
            severity=0.5,
            regions=[7],
            scars={"7": lake},
        )
    )
    state.apply(zone("clear", [5, 7], time=20.0))
    assert state.scar_at(5, 20.0) is None
    assert state.scar_at(5, 19.0) is not None  # (it stood until the clear)
    assert state.scar_at(6, 20.0) is not None  # (not named: still standing)
    kept = state.scar_at(7, 20.0)
    assert kept is not None
    assert kept.kind == "lake"  # (a clear only lifts dead zones)


def test_clearing_where_no_dead_zone_stands_is_refused() -> None:
    state = fresh()
    with pytest.raises(InvalidEventError, match="no dead zone"):
        state.apply(zone("clear", [5], time=20.0))
    state.apply(zone("paint", [5], until=30.0))
    with pytest.raises(InvalidEventError, match="no dead zone"):
        state.apply(zone("clear", [5], time=40.0))  # (it had already ended)


def test_a_later_paint_replaces_an_earlier_one() -> None:
    state = fresh()
    state.apply(zone("paint", [5], strength=0.3))
    state.apply(zone("paint", [5], time=20.0, strength=0.8))
    assert state.scar_at(5, 20.0) == Scar("dead", 20.0, None, 0.8)


@pytest.mark.parametrize(
    "event",
    [
        zone("raze", [5]),
        zone("paint", [5], strength=0.0),
        zone("paint", [5], strength=1.5),
        zone("paint", [5], strength=-0.2),
        zone("paint", [5], until=10.0),  # ends as it starts
        zone("paint", [5], until=5.0),
        zone("paint", [5, 5]),  # duplicate
        zone("paint", [10**6]),  # not on the map
        zone("paint", [-1], region=None),
        zone("paint", [5], region=6),  # event.region is not one of its regions
        zone("paint", [5], label=3),
    ],
)
def test_a_malformed_zone_is_refused_and_leaves_nothing_behind(event: Event) -> None:
    state = fresh()
    with pytest.raises(InvalidEventError):
        state.apply(event)
    assert state.scars == {}


def test_a_zone_names_no_peoples_and_needs_regions() -> None:
    state = fresh()
    with pytest.raises(InvalidEventError):
        state.apply(replace(zone("paint", [5]), actors=("a",)))
    with pytest.raises(InvalidEventError):
        state.apply(replace(zone("paint", [5]), payload={"action": "paint", "strength": 1.0}))
    with pytest.raises(InvalidEventError):
        state.apply(
            replace(zone("paint", [5]), payload={"action": "paint", "regions": [], "strength": 1})
        )
    assert state.scars == {}


def test_the_holder_of_zoned_land_is_committed_first_with_its_suzerain() -> None:
    state = fresh()
    state.apply(make_event(K.EXPANSION, ("b",), time=1.0, region=6))
    grown = state.population_at("b", 10.0)  # (at the capacity before the zone)
    state.apply(zone("paint", [6], strength=1.0))
    assert state.peoples["b"].as_of == 10.0
    assert state.peoples["b"].population == pytest.approx(grown)
    assert state.capacity_of("b") == pytest.approx(
        state.ctx.capacity[1] + 0.05 * state.ctx.capacity[6]
    )


def test_a_people_on_dead_land_shrinks_and_recovers_when_the_zone_is_lifted() -> None:
    state = fresh()
    full = state.capacity_of("a")
    state.apply(zone("paint", [0], strength=1.0))  # a's only region (the founding region 0)
    assert state.capacity_of("a") == pytest.approx(full * 0.05)
    low = state.population_at("a", 400.0)
    assert 0 < low < state.peoples["a"].population
    state.apply(zone("clear", [0], time=410.0))
    assert state.capacity_of("a") == pytest.approx(full)
    assert state.population_at("a", 900.0) > low


def test_a_zone_acts_whatever_scar_effect_is_and_changes_nothing_else() -> None:
    for effect in (0.0, 1.0):
        ctx = ctx_for(scar_effect=effect)
        state = WorldState(ctx, 0.0)
        state.apply(make_event(K.FOUNDING, ("a",), region=0, population=500))
        state.apply(zone("paint", [5], strength=1.0))
        assert state.scar_blocks(5, 10.0)
        assert state.scar_barrier(5, 10.0) == 1.0
    plain = fresh()
    zoned = fresh()
    zoned.apply(zone("paint", [5], strength=1.0))
    assert plain.owner == zoned.owner
    assert plain.region_capacity(0) == zoned.region_capacity(0)


def test_a_history_with_zones_replays_exactly_and_the_overlay_survives_a_copy() -> None:
    ctx = ctx_for()
    events = (
        make_event(K.FOUNDING, ("a",), region=0, population=500),
        zone("paint", [5, 6], time=10.0, strength=0.7, until=80.0),
        zone("paint", [9], time=20.0, strength=0.4),
        zone("clear", [9], time=30.0),
    )
    state = replay(ctx, events, 0.0)
    assert replay(ctx, events, 0.0).snapshot() == state.snapshot()
    assert state.copy().snapshot() == state.snapshot()
    assert state.scar_at(9, 29.0) is not None
    assert state.scar_at(9, 30.0) is None


def test_region_references_see_a_zone() -> None:
    event = zone("paint", [5, 6, 9])
    assert sorted(set(region_ids(event))) == [5, 6, 9]
    from cartulary.history import event_regions, touches_region

    assert event_regions(event) == {5, 6, 9}
    assert touches_region(event, 6)
    assert not touches_region(event, 7)


# ---- text -----------------------------------------------------------------------------------


def test_the_log_text_names_the_zone() -> None:
    text = zone_text("paint", [1, 2], "Wastes of Ash", None)
    assert text == "The Wastes of Ash ({region:1}, {region:2}) are declared a dead zone."
    assert "until the year 90" in zone_text("paint", [1], None, 90.0)
    many = zone_text("paint", [1, 2, 3, 4, 5], None, None)
    assert many.endswith("and 2 more are declared a dead zone.")
    assert zone_text("clear", [1], None, None) == "The dead zone over {region:1} is lifted."


# ---- cells to regions -----------------------------------------------------------------------


def labels() -> Any:
    out = np.full((4, 6), -1, dtype=np.int32)
    out[:, :2] = 0  # region 0: 8 cells
    out[:, 2:5] = 1  # region 1: 12 cells
    return out  # (column 5 is water)


def test_a_region_counts_when_enough_of_its_cells_are_painted() -> None:
    grid = labels()
    cells = [(x, y) for y in range(4) for x in range(2)]  # all of region 0
    painted = flat_indices(cells, 6, 4)
    assert regions_under(grid, painted) == [0]
    half_of_one = flat_indices([(2, 0), (2, 1), (2, 2), (2, 3), (3, 0), (3, 1)], 6, 4)
    assert regions_under(grid, half_of_one, 0.5) == [1]  # exactly half: counts
    assert regions_under(grid, half_of_one, 0.51) == []
    assert regions_under(grid, half_of_one, 0.0) == [1]  # a single painted cell is enough at 0
    water = flat_indices([(5, 0), (5, 1)], 6, 4)
    assert regions_under(grid, water, 0.0) == []
    assert regions_under(grid, [], 0.5) == []


def test_painted_cells_are_counted_once_and_must_lie_on_the_map() -> None:
    grid = labels()
    twice = flat_indices([(0, 0)] * 50, 6, 4)
    assert regions_under(grid, twice, 0.5) == []  # (fifty paints of one cell are one cell)
    with pytest.raises(ProjectError):
        flat_indices([(6, 0)], 6, 4)
    with pytest.raises(ProjectError):
        flat_indices([(0, -1)], 6, 4)
    with pytest.raises(ProjectError):
        regions_under(grid, [24], 0.5)
    with pytest.raises(ProjectError):
        regions_under(grid, [0], 1.5)


# ---- engine ---------------------------------------------------------------------------------


def bands() -> tuple[Any, list[int]]:
    """Five one-region bands, F P F P F, west to east."""
    cells = np.zeros((6, 50), dtype=np.uint8)
    for i in range(5):
        cells[:, i * 10 : (i + 1) * 10] = int(Terrain.FOREST if i % 2 == 0 else Terrain.PLAINS)
    ctx = make_ctx(
        cells,
        target=60,
        peoples=(make_people("a", cohesion=0.0), make_people("b")),
        params=SimParams(split_chance=1.0, isolation_effect=1.0, barrier_effect=0.0),
        splits=True,
    )
    order = sorted(
        range(len(ctx.regions.regions)), key=lambda r: ctx.regions.regions[r].centroid[0]
    )
    return ctx, order


def realm(seed: int, *, zone_strength: float | None) -> tuple[_Engine, list[int]]:
    ctx, order = bands()
    assert len(order) == 5
    engine = _Engine(ctx, random.Random(seed), 0.0, 1000.0)
    engine.state.apply(make_event(K.FOUNDING, ("a",), region=order[0], population=8000))
    for r in order[1:]:
        engine.state.apply(make_event(K.EXPANSION, ("a",), region=r))
    if zone_strength is not None:
        engine.state.apply(zone("paint", [order[2]], time=1.0, strength=zone_strength))
    return engine, order


def test_a_painted_band_cuts_a_realm_in_pieces_only_from_its_year() -> None:
    engine, order = realm(0, zone_strength=None)
    held = sorted(engine.state.regions_of["a"])
    assert len(engine._holding_pieces(held)) == 1  # pyright: ignore[reportPrivateUsage]
    engine, order = realm(0, zone_strength=0.6)
    pieces = engine._holding_pieces(sorted(engine.state.regions_of["a"]))  # pyright: ignore[reportPrivateUsage]
    assert sorted([order[0], order[1]]) in pieces
    assert sorted([order[3], order[4]]) in pieces
    assert [order[2]] in pieces
    weak, _ = realm(0, zone_strength=0.3)  # a thin blight does not make a wall
    assert len(weak._holding_pieces(sorted(weak.state.regions_of["a"]))) == 1  # pyright: ignore[reportPrivateUsage]


def test_the_cut_off_side_can_secede_and_the_split_is_peaceful() -> None:
    splits = 0
    for seed in range(60):
        engine, _ = realm(seed, zone_strength=0.6)
        if engine._try_isolation("a", 2.0):  # pyright: ignore[reportPrivateUsage]
            (split,) = [e for e in engine.events if e.kind == K.SPLIT]
            assert split.payload["cause"] == "isolation"
            splits += 1
    assert splits > 0


def test_without_a_zone_the_same_realm_never_splits_and_draws_nothing() -> None:
    engine, _ = realm(3, zone_strength=None)
    before = engine.rng.getstate()
    assert engine._try_isolation("a", 2.0) is False  # pyright: ignore[reportPrivateUsage]
    assert engine.rng.getstate() == before


def test_zone_land_is_not_settleable_and_a_zone_adds_no_draw_of_its_own() -> None:
    ctx, order = bands()
    engine = _Engine(ctx, random.Random(0), 0.0, 1000.0)
    engine.state.apply(make_event(K.FOUNDING, ("a",), region=order[0], population=8000))
    before = engine.rng.getstate(), engine.lrng.getstate(), engine.frng.getstate()
    assert engine._settleable(order[1], 2.0)  # pyright: ignore[reportPrivateUsage]
    engine.state.apply(zone("paint", [order[1]], time=1.0, strength=1.0))
    assert not engine._settleable(order[1], 2.0)  # pyright: ignore[reportPrivateUsage]
    assert order[1] not in engine._free_neighbors("a", 2.0)  # pyright: ignore[reportPrivateUsage]
    assert (engine.rng.getstate(), engine.lrng.getstate(), engine.frng.getstate()) == before


def run(seed: int, zones: bool) -> Any:
    ctx = ctx_for("abcd", width=60, height=30, target=40)
    params = replace(ctx.params, disaster_rate=20.0, isolation_effect=1.0, split_chance=0.5)
    ctx = type(ctx)(ctx.regions, ctx.peoples, params)
    homes = assign_homes(tuple(ctx.peoples.values()), ctx, random.Random(seed))
    result = simulate(ctx, homes, rng=random.Random(seed), start=0.0, end=300.0)
    if not zones:
        return ctx, result
    # (a zone laid by hand over the middle of the map, into the middle of that history)
    middle = sorted(range(len(ctx.regions.regions)))[len(ctx.regions.regions) // 2 :][:6]
    return ctx, middle, result


@settings(max_examples=10, deadline=None)
@given(st.integers(0, 10_000))
def test_a_history_with_a_hand_laid_zone_replays_exactly(seed: int) -> None:
    ctx, middle, base = run(seed, True)
    past = [e for e in base.events if e.time < 100.0]
    state = replay(ctx, past, 0.0)
    time = max(100.0, state.now)
    laid = zone(middle, time=time, strength=0.8, until=time + 120.0)
    # (the zone, then the engine continuing from there, must replay to the same world)
    engine = _Engine(
        ctx,
        random.Random(seed),
        time,
        300.0,
        random.Random(f"{seed}:d"),
        lore_rng=random.Random(f"{seed}:l"),
        fate_rng=random.Random(f"{seed}:f"),
    )
    result = engine.resume(
        state, from_time=time, reserved_ids={e.id for e in past}, forced=[laid], past=past
    )
    events = (*past, *result.events)
    check_history(ctx, type(base)(events, result.state), 0.0, 300.0)
    again = replay(ctx, events, 0.0)
    assert again.scars == result.state.scars
    assert again.snapshot() == result.state.snapshot()


# ---- editing --------------------------------------------------------------------------------


@functools.cache
def world() -> Project:
    config = ProjectConfig(
        name="zones", seed=5, target_cells_per_region=60, sim=QUIET, end_year=600.0
    )
    return simulate_project(fill_peoples(project(config=config), 3))


def held_regions(p: Project, time: float) -> list[int]:
    _, state = world_at(p, time)
    return [r for r, owner in enumerate(state.owner) if owner is not None]


def test_a_zone_event_is_built_checked_and_pinned_by_insert() -> None:
    p = world()
    regions = held_regions(p, 200.0)[:2]
    event = zone_event(p, new_event_id(p), "paint", 200.0, regions, strength=0.7, label="Ash")
    assert event.kind is K.ZONE
    assert event.region == min(regions)
    assert event.payload["regions"] == sorted(regions)
    assert event.payload["label"] == "Ash"
    result = insert_event(p, event, mode="resimulate")
    inserted = next(e for e in result.project.events if e.id == event.id)
    assert inserted.pinned
    assert inserted.source == "dm"
    _, state = world_at(result.project, 300.0)
    assert state.scar_at(regions[0], 300.0) is not None


def test_a_zone_keeps_the_past_and_a_re_simulation_keeps_the_zone() -> None:
    p = world()
    regions = held_regions(p, 200.0)[:2]
    event = zone_event(p, new_event_id(p), "paint", 200.0, regions, strength=0.9)
    laid = insert_event(p, event).project
    before = [e for e in p.ordered_events() if e.time < 200.0]
    assert [e for e in laid.ordered_events() if e.time < 200.0] == before
    again = reroll(laid, 0.0, variant=3).project
    kept = next(e for e in again.events if e.id == event.id)
    assert kept.pinned
    _, state = world_at(again, 599.0)
    assert state.scar_at(regions[0], 599.0) is not None


def test_deleting_the_zone_removes_its_effect() -> None:
    p = world()
    regions = held_regions(p, 200.0)[:2]
    event = zone_event(p, new_event_id(p), "paint", 200.0, regions)
    laid = insert_event(p, event).project
    gone = delete_event(laid, event.id, mode="resimulate").project
    assert not any(e.kind is K.ZONE for e in gone.events)
    _, state = world_at(gone, 599.0)
    assert state.scars == {}


def test_a_zone_can_be_edited_by_record_and_by_re_simulation() -> None:
    p = world()
    regions = held_regions(p, 200.0)[:1]
    event = zone_event(p, new_event_id(p), "paint", 200.0, regions, strength=0.5)
    laid = insert_event(p, event).project
    text = edit_event(laid, event.id, {"text": "The Barrens are cursed."}).project
    assert next(e for e in text.events if e.id == event.id).text == "The Barrens are cursed."
    stronger = {**event.payload, "strength": 1.0}
    changed = edit_event(laid, event.id, {"payload": stronger}, mode="resimulate").project
    _, state = world_at(changed, 599.0)
    scar = state.scar_at(regions[0], 599.0)
    assert scar is not None
    assert scar.strength == 1.0


def test_a_clear_lifts_the_zone_and_deleting_the_paint_under_it_is_refused_by_record() -> None:
    p = world()
    regions = held_regions(p, 200.0)[:1]
    paint = zone_event(p, new_event_id(p), "paint", 200.0, regions)
    laid = insert_event(p, paint).project
    lift = zone_event(laid, new_event_id(laid), "clear", 400.0, regions)
    lifted = insert_event(laid, lift).project
    _, state = world_at(lifted, 599.0)
    assert state.scar_at(regions[0], 599.0) is None
    assert state.scar_at(regions[0], 399.0) is not None
    from cartulary.edit import EditConflictError

    with pytest.raises(EditConflictError):
        delete_event(lifted, paint.id, mode="record")


@pytest.mark.parametrize(
    "kwargs",
    [
        {"action": "raze"},
        {"regions": []},
        {"regions": [10**6]},
        {"strength": 0.0},
        {"strength": 2.0},
        {"until": 100.0},  # before it starts
        {"time": float("inf")},
        {"action": "clear"},  # nothing stands there yet
    ],
)
def test_a_bad_zone_order_is_a_project_error(kwargs: dict[str, Any]) -> None:
    p = world()
    args: dict[str, Any] = {
        "action": "paint",
        "time": 200.0,
        "regions": held_regions(p, 200.0)[:1],
        "strength": 1.0,
        "until": None,
    }
    args.update(kwargs)
    with pytest.raises(ProjectError):
        zone_event(
            p,
            "dm1",
            args["action"],
            args["time"],
            args["regions"],
            strength=args["strength"],
            until=args["until"],
        )


def test_a_label_is_cleaned_before_it_reaches_the_log() -> None:
    p = world()
    regions = held_regions(p, 200.0)[:1]
    event = zone_event(
        p, "dm1", "paint", 200.0, regions, label="  The {people:a}   Wastes} " + "x" * 500
    )
    label = event.payload["label"]
    assert isinstance(label, str)
    assert "{" not in label
    assert "}" not in label
    assert "  " not in label
    assert len(label) <= 120
    blank = zone_event(p, "dm2", "paint", 200.0, regions, label="  {}  ")
    assert "label" not in blank.payload
