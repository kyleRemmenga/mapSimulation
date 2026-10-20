"""Travel cost: hard borders (mountains, hills, rivers) are crossed less often."""

from collections import Counter

import pytest

from mapsimulation.model import EventKind as K
from sim_helpers import make_event, make_people
from test_land_value import engine_with, strip_world


def test_ease_is_exactly_one_when_off_and_falls_with_the_barrier_when_on() -> None:
    off, region = strip_world(0.0, 0.0)
    engine = engine_with(off)
    plains, mountain = region["PLAINS"], region["MOUNTAIN"]
    assert engine._ease(plains, mountain) == 1.0  # pyright: ignore[reportPrivateUsage]
    on, region = strip_world(0.0, 0.5)
    engine = engine_with(on)
    wall = on.regions.barrier(plains, mountain)
    assert wall > 0.5
    assert engine._ease(plains, mountain) == pytest.approx(1 / (1 + 0.5 * wall))  # pyright: ignore[reportPrivateUsage]
    assert engine._ease(plains, region["FOREST"]) > engine._ease(plains, mountain)  # pyright: ignore[reportPrivateUsage]


def test_route_and_border_ease_pick_the_easiest_crossing() -> None:
    ctx, region = strip_world(0.0, 1.0)
    engine = engine_with(ctx)
    engine.state.apply(make_event(K.FOUNDING, ("a",), region=region["PLAINS"], population=100))
    engine.state.apply(make_event(K.FOUNDING, ("b",), region=region["MOUNTAIN"], population=100))
    forest, mountain = region["FOREST"], region["MOUNTAIN"]
    assert engine._route_ease("a", forest) > engine._route_ease("a", mountain)  # pyright: ignore[reportPrivateUsage]
    assert engine._border_ease("a", "b") == engine._ease(region["PLAINS"], mountain)  # pyright: ignore[reportPrivateUsage]
    assert engine._border_ease("b", "a") == engine._border_ease("a", "b")  # pyright: ignore[reportPrivateUsage]
    # nobody to cross to: unaffected
    assert engine._border_ease("a", "c") == 1.0  # pyright: ignore[reportPrivateUsage]


def settler(effect: float, seed: int) -> str | None:
    ctx, region = strip_world(0.0, effect)
    engine = engine_with(ctx, seed)
    engine.ctx.peoples["a"] = make_people("a", ambition=1.0)
    engine.state.apply(make_event(K.FOUNDING, ("a",), region=region["PLAINS"], population=100))
    engine.state.peoples["a"].population = engine.state.capacity_of("a") * 2
    engine._act("a", 1.0)  # pyright: ignore[reportPrivateUsage]
    moves = [e for e in engine.events if e.kind == K.EXPANSION]
    if not moves:
        return None
    return "MOUNTAIN" if moves[0].region == region["MOUNTAIN"] else "FOREST"


def test_settlers_prefer_the_easier_way_in_only_when_the_effect_is_on() -> None:
    def mountain_share(effect: float) -> float:
        picks = Counter(settler(effect, seed) for seed in range(400))
        return picks["MOUNTAIN"] / (picks["MOUNTAIN"] + picks["FOREST"])

    off = mountain_share(0.0)
    assert mountain_share(1.0) < 0.8 * off  # mountains hold few people, so off is small already


def test_a_hard_way_in_slows_expansion_itself() -> None:
    def moves(effect: float) -> int:
        return sum(settler(effect, seed) is not None for seed in range(400))

    assert moves(1.0) < moves(0.0)


def war_target(effect: float, seed: int) -> str:
    ctx, region = strip_world(0.0, effect)
    engine = engine_with(ctx, seed)
    engine.state.apply(make_event(K.FOUNDING, ("a",), region=region["PLAINS"], population=100))
    engine.state.apply(make_event(K.FOUNDING, ("b",), region=region["FOREST"], population=100))
    engine.state.apply(make_event(K.FOUNDING, ("c",), region=region["MOUNTAIN"], population=100))
    engine._maybe_declare_war("a", 1.0)  # pyright: ignore[reportPrivateUsage]
    (declared,) = [e for e in engine.events if e.kind == K.WAR_DECLARED]
    return declared.actors[1]


def test_wars_cross_hard_borders_less_often_only_when_the_effect_is_on() -> None:
    def hard_share(effect: float) -> float:
        picks = Counter(war_target(effect, seed) for seed in range(400))
        return picks["c"] / sum(picks.values())

    assert 0.4 < hard_share(0.0) < 0.6
    assert hard_share(1.0) < 0.4


def trade_partner(effect: float, seed: int) -> str | None:
    ctx, region = strip_world(0.0, effect)
    engine = engine_with(ctx, seed)
    for pid, terrain in (("a", "PLAINS"), ("b", "FOREST"), ("c", "MOUNTAIN")):
        engine.ctx.peoples[pid] = make_people(pid, mercantilism=1.0)
        engine.state.apply(make_event(K.FOUNDING, (pid,), region=region[terrain], population=100))
    if not engine._try_trade("a", 1.0):  # pyright: ignore[reportPrivateUsage]
        return None
    (opened,) = [e for e in engine.events if e.kind == K.TRADE]
    return opened.actors[1]


def test_trade_partners_across_hard_borders_are_chosen_less_often() -> None:
    def hard_share(effect: float) -> float:
        picks = Counter(trade_partner(effect, seed) for seed in range(600))
        return picks["c"] / (picks["b"] + picks["c"])

    assert 0.4 < hard_share(0.0) < 0.6
    assert hard_share(1.0) < 0.4


def test_with_the_effect_off_barriers_change_nothing() -> None:
    """On a real mountainous map, a history with barrier_effect=0 is identical whether or not the
    map has any border barriers: the off switch leaves no trace."""
    import random
    from dataclasses import replace

    from mapsimulation.mapgen import Template, generate_terrain
    from mapsimulation.model import SimParams
    from mapsimulation.regions import build_regions
    from mapsimulation.sim.engine import simulate
    from mapsimulation.sim.setup import assign_homes
    from mapsimulation.sim.state import SimContext

    regions = build_regions(
        generate_terrain(Template.MOUNTAINOUS, 60, 40, 3),
        seed=3,
        target_cells_per_region=30,
        layout=2,
    )
    assert any(v > 0 for v in regions.barriers.values())
    peoples = tuple(make_people(f"p{i}", belligerence=0.4 + 0.1 * i) for i in range(4))
    params = replace(
        SimParams(), barrier_effect=0.0, isolation_effect=0.0
    )  # (isolation reads barriers too)

    def run(region_map: object) -> tuple[object, ...]:
        ctx = SimContext(region_map, {p.id: p for p in peoples}, params)  # type: ignore[arg-type]
        homes = assign_homes(peoples, ctx, random.Random(5))
        result = simulate(ctx, homes, rng=random.Random(5), start=0.0, end=600.0)
        return result.events

    assert run(regions) == run(replace(regions, barriers={}))
    on = replace(params, barrier_effect=1.0)
    ctx_on = SimContext(regions, {p.id: p for p in peoples}, on)
    homes = assign_homes(peoples, ctx_on, random.Random(5))
    changed = simulate(ctx_on, homes, rng=random.Random(5), start=0.0, end=600.0).events
    assert changed != run(regions)  # and with it on, the barriers really do matter


def test_a_sea_crossing_is_harder_than_open_ground_but_easier_than_a_wall() -> None:
    from mapsimulation.model import SimParams
    from test_sim_sea import two_islands

    ctx = two_islands(
        params=SimParams(barrier_effect=1.0), peoples=(make_people("a"), make_people("b"))
    )
    engine = engine_with(ctx)
    last = len(ctx.regions.regions) - 1
    engine.state.apply(make_event(K.FOUNDING, ("a",), region=0, population=100))
    engine.state.apply(make_event(K.FOUNDING, ("b",), region=last, population=100))
    assert last not in ctx.regions.neighbors[0]  # (only the sea joins them)
    assert engine._border_ease("a", "b") == 1.0  # pyright: ignore[reportPrivateUsage]
    over_sea = engine._border_ease("a", "b", sea=True)  # pyright: ignore[reportPrivateUsage]
    assert over_sea == pytest.approx(1 / 1.5)
    wall, region = strip_world(0.0, 1.0)
    walled = engine_with(wall)
    walled.state.apply(make_event(K.FOUNDING, ("a",), region=region["PLAINS"], population=100))
    walled.state.apply(make_event(K.FOUNDING, ("b",), region=region["MOUNTAIN"], population=100))
    assert walled._border_ease("a", "b", sea=True) < over_sea  # pyright: ignore[reportPrivateUsage]
