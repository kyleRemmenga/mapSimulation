"""Land value: coasts, ore and grain make a region worth more to settle and fight over."""

import random
from collections import Counter

import numpy as np
import pytest

from mapsimulation.mapgrid import Terrain
from mapsimulation.model import EventKind as K
from mapsimulation.model import SimParams
from mapsimulation.sim.engine import _Engine  # pyright: ignore[reportPrivateUsage]
from mapsimulation.sim.state import SimContext
from sim_helpers import make_ctx, make_event, make_people

P, M, F, W = Terrain.PLAINS, Terrain.MOUNTAIN, Terrain.FOREST, Terrain.WATER


def strip_world(
    land_value: float, barrier_effect: float = 0.0
) -> tuple[SimContext, dict[str, int]]:
    """Three side-by-side blocks (forest, plains, mountain), one region each, none coastal, so the
    test can name them. The plains block lies between the other two."""
    cells = np.zeros((6, 30), dtype=np.uint8)
    cells[:, :10] = int(F)
    cells[:, 10:20] = int(P)
    cells[:, 20:] = int(M)
    ctx = make_ctx(
        cells,
        target=60,
        peoples=(make_people("a"), make_people("b"), make_people("c")),
        params=SimParams(land_value=land_value, barrier_effect=barrier_effect),
    )
    by_terrain = {
        ctx.regions.regions[r].dominant_terrain.name: r for r in range(len(ctx.regions.regions))
    }
    return ctx, by_terrain


def test_value_is_one_everywhere_when_the_effect_is_off() -> None:
    ctx, _ = strip_world(0.0)
    assert ctx.value == (1.0,) * len(ctx.regions.regions)


def test_ore_and_grain_raise_value_and_forest_does_not() -> None:
    ctx, region = strip_world(0.5)
    assert ctx.value[region["FOREST"]] == 1.0
    assert ctx.value[region["PLAINS"]] > 1.0
    assert ctx.value[region["MOUNTAIN"]] > ctx.value[region["PLAINS"]]


def test_value_scales_with_the_setting() -> None:
    low, region = strip_world(0.2)
    high, _ = strip_world(0.8)
    m = region["MOUNTAIN"]
    assert high.value[m] - 1.0 == pytest.approx(4 * (low.value[m] - 1.0))


def test_a_coast_is_worth_more_than_the_same_land_inland() -> None:
    inland = np.full((8, 8), int(F), dtype=np.uint8)
    coastal = inland.copy()
    coastal[0, :] = int(W)
    params = SimParams(land_value=0.5)
    a = make_ctx(inland, target=100, params=params)
    b = make_ctx(coastal, target=100, params=params)
    assert a.regions.regions[0].coastal is False
    assert b.regions.regions[0].coastal is True
    assert b.value[0] > a.value[0] == 1.0


def engine_with(ctx: SimContext, seed: int = 0) -> _Engine:
    return _Engine(ctx, random.Random(seed), 0.0, 1000.0)


def test_appeal_is_capacity_when_off_and_favours_rich_land_when_on() -> None:
    off, region = strip_world(0.0)
    engine = engine_with(off)
    for r in range(len(off.regions.regions)):
        assert engine._appeal(r) == off.capacity[r]  # pyright: ignore[reportPrivateUsage]
    on, region = strip_world(0.5)
    engine = engine_with(on)
    ratio_on = engine._appeal(region["MOUNTAIN"]) / engine._appeal(region["PLAINS"])  # pyright: ignore[reportPrivateUsage]
    ratio_off = off.capacity[region["MOUNTAIN"]] / off.capacity[region["PLAINS"]]
    assert ratio_on > ratio_off


def test_prize_is_one_when_off_and_the_mean_value_of_reachable_holdings_when_on() -> None:
    off, region = strip_world(0.0)
    engine = engine_with(off)
    engine.state.apply(make_event(K.FOUNDING, ("a",), region=region["FOREST"], population=100))
    engine.state.apply(make_event(K.FOUNDING, ("b",), region=region["PLAINS"], population=100))
    assert engine._prize("a", "b") == 1.0  # pyright: ignore[reportPrivateUsage]

    on, region = strip_world(0.5)
    engine = engine_with(on)
    engine.state.apply(make_event(K.FOUNDING, ("a",), region=region["FOREST"], population=100))
    engine.state.apply(make_event(K.FOUNDING, ("b",), region=region["PLAINS"], population=100))
    assert engine._prize("a", "b") == on.value[region["PLAINS"]]  # pyright: ignore[reportPrivateUsage]
    assert engine._prize("a", "b") > 1.0  # pyright: ignore[reportPrivateUsage]
    # a rival beyond reach (the mountains, two blocks away from the forest) is just ordinary
    engine.state.apply(make_event(K.FOUNDING, ("c",), region=region["MOUNTAIN"], population=100))
    assert engine._prize("a", "c") == 1.0  # pyright: ignore[reportPrivateUsage]


def first_taken(land_value: float, seed: int) -> str:
    """The winner holds the plains between a forest and a mountain region the loser holds; one
    region is seized, and this says which."""
    ctx, region = strip_world(land_value)
    engine = engine_with(ctx, seed)
    engine.state.apply(make_event(K.FOUNDING, ("a",), region=region["PLAINS"], population=100))
    engine.state.apply(make_event(K.FOUNDING, ("b",), region=region["FOREST"], population=100))
    engine.state.apply(make_event(K.EXPANSION, ("b",), region=region["MOUNTAIN"]))
    (taken,) = engine._take_regions("a", "b", 0.3)  # pyright: ignore[reportPrivateUsage]
    return "MOUNTAIN" if taken == region["MOUNTAIN"] else "FOREST"


def test_richer_border_land_is_seized_first_only_when_the_effect_is_on() -> None:
    def mountain_share(land_value: float) -> float:
        picks = Counter(first_taken(land_value, seed) for seed in range(400))
        return picks["MOUNTAIN"] / sum(picks.values())

    assert 0.4 < mountain_share(0.0) < 0.6  # a coin flip between two border regions
    assert mountain_share(1.0) > 0.6


def war_target(land_value: float, seed: int) -> str:
    """Whom the people on the plains declare war on: a poor forest people or a mountain people."""
    ctx, region = strip_world(land_value)
    engine = engine_with(ctx, seed)
    engine.state.apply(make_event(K.FOUNDING, ("a",), region=region["PLAINS"], population=100))
    engine.state.apply(make_event(K.FOUNDING, ("b",), region=region["FOREST"], population=100))
    engine.state.apply(make_event(K.FOUNDING, ("c",), region=region["MOUNTAIN"], population=100))
    engine._maybe_declare_war("a", 1.0)  # pyright: ignore[reportPrivateUsage]
    (declared,) = [e for e in engine.events if e.kind == K.WAR_DECLARED]
    return declared.actors[1]


def test_war_targets_favour_rich_land_only_when_the_effect_is_on() -> None:
    # Both rivals border the plains but only the mountain people holds ore; forest is ordinary.
    # (The mountains do not touch the forest, so each war is a separate border.)
    def mountain_share(land_value: float) -> float:
        picks = Counter(war_target(land_value, seed) for seed in range(400))
        return picks["c"] / sum(picks.values())

    assert 0.4 < mountain_share(0.0) < 0.6
    assert mountain_share(1.0) > 0.6


def settler(land_value: float, seed: int) -> str | None:
    """Which free region a crowded people on the plains settle, if they expand this time."""
    ctx, region = strip_world(land_value)
    engine = engine_with(ctx, seed)
    # an eager people so crowded it must expand
    engine.ctx.peoples["a"] = make_people("a", ambition=1.0)
    engine.state.apply(make_event(K.FOUNDING, ("a",), region=region["PLAINS"], population=100))
    capacity = engine.state.capacity_of("a")
    engine.state.peoples["a"].population = capacity * 2
    engine._act("a", 1.0)  # pyright: ignore[reportPrivateUsage]
    moves = [e for e in engine.events if e.kind == K.EXPANSION]
    if not moves:
        return None
    return "MOUNTAIN" if moves[0].region == region["MOUNTAIN"] else "FOREST"


def test_settlers_favour_rich_free_land_only_when_the_effect_is_on() -> None:
    def mountain_share(land_value: float) -> float:
        picks = Counter(settler(land_value, seed) for seed in range(400))
        assert picks["MOUNTAIN"] + picks["FOREST"] > 200  # they do expand
        return picks["MOUNTAIN"] / (picks["MOUNTAIN"] + picks["FOREST"])

    off = mountain_share(0.0)
    assert mountain_share(1.0) > off + 0.1
