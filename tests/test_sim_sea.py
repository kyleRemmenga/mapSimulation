"""Sea settlement and naval war: engine behavior and reducer validation."""

import random
from typing import Any, cast

import numpy as np
import pytest
from pydantic import ValidationError

from mapsimulation.mapgrid import Terrain
from mapsimulation.model import Event, EventKind, People, SimParams
from mapsimulation.sim.engine import SimResult, _Engine, simulate  # pyright: ignore[reportPrivateUsage]
from mapsimulation.sim.state import InvalidEventError, SimContext, WorldState, replay
from sim_helpers import make_ctx, make_event, make_people
from test_sim_engine import check_history

K = EventKind
PLAINS = int(Terrain.PLAINS)


def two_islands(
    gap: int = 4,
    *,
    left_width: int = 10,
    params: SimParams | None = None,
    peoples: tuple[People, ...] = (),
) -> SimContext:
    """Left island ``left_width`` wide, right island 10 wide, ``gap`` water columns between."""
    cells = np.zeros((10, left_width + gap + 10), dtype=np.uint8)
    cells[:, :left_width] = PLAINS
    cells[:, left_width + gap :] = PLAINS
    return make_ctx(cells, target=100, peoples=peoples, params=params)


def run(ctx: SimContext, homes: dict[str, int], *, seed: int = 1, end: float = 800.0) -> SimResult:
    return simulate(ctx, homes, rng=random.Random(seed), start=0.0, end=end)


def by_sea(events: tuple[Event, ...], kind: EventKind) -> list[Event]:
    return [e for e in events if e.kind == kind and e.payload.get("by_sea") is True]


# ---- reducer validation ------------------------------


def fresh_state() -> WorldState:
    ctx = two_islands(peoples=(make_people("a"),))
    state = WorldState(ctx, 0.0)
    state.apply(make_event(K.FOUNDING, ("a",), region=0, population=100))
    return state


def test_a_sea_settlement_is_recorded_like_any_expansion() -> None:
    state = fresh_state()
    state.apply(make_event(K.EXPANSION, ("a",), time=5.0, region=1, by_sea=True, from_region=0))
    assert state.owner[1] == "a"


@pytest.mark.parametrize(
    ("payload", "match"),
    [
        ({"by_sea": "yes", "from_region": 0}, "by_sea must be true or false"),
        ({"by_sea": 1, "from_region": 0}, "by_sea must be true or false"),
        ({"by_sea": True}, "needs from_region"),
        ({"by_sea": True, "from_region": "0"}, "from_region must be a region number"),
        ({"by_sea": True, "from_region": True}, "from_region must be a region number"),
        ({"by_sea": True, "from_region": 1}, "does not own region 1"),
        ({"by_sea": True, "from_region": 999}, "does not own region 999"),
        ({"by_sea": True, "from_region": -1}, "does not own region -1"),
        ({"from_region": 1}, "does not own region 1"),
    ],
)
def test_sea_settlement_payload_validation(payload: dict[str, object], match: str) -> None:
    state = fresh_state()
    with pytest.raises(InvalidEventError, match=match):
        state.apply(make_event(K.EXPANSION, ("a",), time=5.0, region=1, **payload))
    assert state.owner[1] is None  # a rejected event changes nothing


def test_land_expansion_without_a_payload_still_works() -> None:
    state = fresh_state()
    state.apply(make_event(K.EXPANSION, ("a",), time=5.0, region=1))
    assert state.owner[1] == "a"


def test_the_reducer_does_not_second_guess_sea_links() -> None:
    """History events are facts: a later change to sea_range must not invalidate them."""
    ctx = two_islands(  # far beyond the default range
        gap=30, peoples=(make_people("a"),), params=SimParams(sea_bridge=0.0)
    )
    assert not any(ctx.sea)
    state = WorldState(ctx, 0.0)
    state.apply(make_event(K.FOUNDING, ("a",), region=0, population=100))
    state.apply(make_event(K.EXPANSION, ("a",), time=1.0, region=1, by_sea=True, from_region=0))
    assert state.owner[1] == "a"


# ---- sea settlement ------------------------------


def settler_ctx(**params: object) -> SimContext:
    p = make_people("a", ambition=1.0, seafaring=1.0, belligerence=0.0, martial=0.0)
    return two_islands(peoples=(p,), params=SimParams(**params))  # type: ignore[arg-type]


def test_a_crowded_people_with_no_free_land_sails_to_the_next_island() -> None:
    ctx = settler_ctx()
    assert ctx.sea[0] == frozenset({1})
    assert ctx.sea[1] == frozenset({0})
    result = run(ctx, {"a": 0})
    voyages = by_sea(result.events, K.EXPANSION)
    assert len(voyages) == 1  # exactly one free coast to settle
    assert voyages[0].region == 1
    assert voyages[0].payload["from_region"] == 0
    assert result.state.owner == ["a", "a"]
    assert "sail" in voyages[0].text
    check_history(ctx, result, 0.0, 800.0)


def test_nobody_sails_when_sea_travel_is_off_or_out_of_range() -> None:
    for params in (
        SimParams(sea_range=0.0),
        SimParams(sea_range=3.0, sea_bridge=0.0),
    ):  # gap 4 needs range 5
        ctx = two_islands(
            peoples=(make_people("a", ambition=1.0, seafaring=1.0, belligerence=0.0, martial=0.0),),
            params=params,
        )
        result = run(ctx, {"a": 0})
        assert not by_sea(result.events, K.EXPANSION)
        assert result.state.owner == ["a", None]


def test_a_bridge_lets_a_people_sail_beyond_the_range() -> None:
    ctx = two_islands(
        gap=30,
        peoples=(make_people("a", ambition=1.0, seafaring=1.0, belligerence=0.0, martial=0.0),),
        params=SimParams(sea_settlement_chance=1.0, sea_gap_effect=0.0),
    )
    assert ctx.sea[0] == frozenset({1})
    assert by_sea(run(ctx, {"a": 0}).events, K.EXPANSION)


def test_a_people_must_be_crowded_before_it_sails() -> None:
    earliest = min(
        by_sea(run(settler_ctx(), {"a": 0}, seed=s).events, K.EXPANSION)[0].time for s in range(25)
    )
    # founding at 50% of capacity reaches the 70% crowding threshold after ~28 years of growth
    assert earliest >= 28.0


def test_settlement_chance_controls_how_soon_people_sail() -> None:
    def mean_first_voyage(chance: float) -> float:
        times: list[float] = []
        for seed in range(25):
            events = run(settler_ctx(sea_settlement_chance=chance), {"a": 0}, seed=seed).events
            times.append(by_sea(events, K.EXPANSION)[0].time)
        return sum(times) / len(times)

    assert mean_first_voyage(0.05) > 1.5 * mean_first_voyage(1.0)


def test_no_one_sails_while_there_is_free_land_to_walk_to() -> None:
    # A lukewarm expander often passes on settling the free neighbouring region on its own
    # island; it still must not take to the boats while that land is available.
    p = make_people("a", ambition=0.0, seafaring=0.0, belligerence=0.0, martial=0.0)
    params = SimParams(sea_settlement_chance=1.0, sea_gap_effect=0.0)
    ctx = two_islands(left_width=20, peoples=(p,), params=params)
    home = 0
    assert len(ctx.regions.regions_on_landmass(ctx.regions.regions[home].landmass)) == 2
    checked = 0
    for seed in range(60):
        walked = False
        for e in run(ctx, {"a": home}, seed=seed, end=600.0).events:
            if e.kind != K.EXPANSION:
                continue
            if e.payload.get("by_sea"):
                assert walked, "sailed before settling the free land on its own island"
                checked += 1
                break
            walked = True
    assert checked > 10  # the scenario does reach the sea in many runs, so the check bites


def test_every_voyage_follows_a_real_sea_link_between_different_landmasses() -> None:
    cells = np.zeros((40, 100), dtype=np.uint8)
    for top, left, h, w in ((2, 2, 14, 20), (22, 5, 14, 25), (4, 40, 12, 18), (24, 45, 10, 30)):
        cells[top : top + h, left : left + w] = PLAINS
    peoples = tuple(
        make_people(f"p{i}", ambition=0.9, seafaring=0.9, belligerence=0.4, martial=0.4)
        for i in range(3)
    )
    ctx = make_ctx(cells, target=40, peoples=peoples)
    homes = {p.id: ctx.regions.regions_on_landmass(i)[0].id for i, p in enumerate(peoples)}
    voyages = 0
    for seed in range(8):
        result = run(ctx, homes, seed=seed, end=1200.0)
        check_history(ctx, result, 0.0, 1200.0)
        for e in by_sea(result.events, K.EXPANSION):
            origin = e.payload["from_region"]
            assert isinstance(origin, int)
            assert e.region in ctx.sea[origin]
            assert (
                ctx.regions.regions[origin].landmass != ctx.regions.regions[e.region or 0].landmass
            )
            voyages += 1
    assert voyages > 5


def three_islands() -> SimContext:
    """A plains home island, with a forest island and a desert island both across the water."""
    cells = np.zeros((20, 24), dtype=np.uint8)
    cells[:, :10] = PLAINS
    cells[0:9, 14:24] = int(Terrain.FOREST)
    cells[11:20, 14:24] = int(Terrain.DESERT)
    peoples = (make_people("a", ambition=1.0, seafaring=1.0),)
    params = SimParams(sea_settlement_chance=1.0, sea_gap_effect=0.0)
    return make_ctx(cells, target=1000, peoples=peoples, params=params)


def sail_once(ctx: SimContext, seed: int, expansionism: float = 1.0) -> Event | None:
    engine = _Engine(ctx, random.Random(seed), 0.0, 100.0)
    # only seafaring may matter: ambition is held at the opposite value
    engine.ctx.peoples["a"] = make_people("a", seafaring=expansionism, ambition=1.0 - expansionism)
    engine.state.apply(make_event(K.FOUNDING, ("a",), region=0, population=500))
    engine._try_sea_settlement("a", 1.0)  # pyright: ignore[reportPrivateUsage]
    return engine.events[-1] if engine.events else None


def test_voyagers_favour_richer_coasts() -> None:
    ctx = three_islands()
    forest = next(r.id for r in ctx.regions.regions if r.dominant_terrain == Terrain.FOREST)
    desert = next(r.id for r in ctx.regions.regions if r.dominant_terrain == Terrain.DESERT)
    assert {forest, desert} <= ctx.sea[0]
    picks = [e.region for e in (sail_once(ctx, s) for s in range(500)) if e is not None]
    share = picks.count(forest) / len(picks)
    assert picks.count(forest) + picks.count(desert) == len(picks)
    assert 0.7 < share < 0.9  # capacities 0.6 : 0.15 -> about 0.8


def test_less_expansionist_peoples_sail_less_often() -> None:
    params = SimParams(sea_settlement_chance=0.3)
    ctx = two_islands(peoples=(make_people("a"),), params=params)

    def rate(expansionism: float) -> float:
        sailed = sum(sail_once(ctx, s, expansionism) is not None for s in range(2000))
        return sailed / 2000

    assert 0.06 < rate(0.0) < 0.12  # 0.3 * (0.3 + 0.7 * 0) = 0.09
    assert 0.25 < rate(1.0) < 0.35  # 0.3 * (0.3 + 0.7 * 1) = 0.30


def test_boats_leave_from_the_lowest_numbered_owned_region_that_reaches_the_target() -> None:
    cells = np.zeros((10, 36), dtype=np.uint8)
    cells[:, 0:10] = PLAINS  # left island
    cells[:, 14:24] = PLAINS  # middle island: owned, and also within range of the right island
    cells[:, 28:36] = PLAINS  # right island: the free coast
    ctx = make_ctx(
        cells,
        target=100,
        peoples=(make_people("a", ambition=1.0, seafaring=1.0),),
        params=SimParams(sea_settlement_chance=1.0, sea_gap_effect=0.0),
    )
    by_x = sorted(ctx.regions.regions, key=lambda r: r.centroid[0])
    left, middle, right = (r.id for r in by_x)
    assert right in ctx.sea[middle]
    for seed in range(20):
        engine = _Engine(ctx, random.Random(seed), 0.0, 100.0)
        engine.state.apply(make_event(K.FOUNDING, ("a",), region=left, population=500))
        engine.state.apply(make_event(K.EXPANSION, ("a",), region=middle))
        engine._try_sea_settlement("a", 1.0)  # pyright: ignore[reportPrivateUsage]
        voyage = next(e for e in reversed(engine.events) if e.kind == K.EXPANSION)
        assert voyage.region == right
        assert voyage.payload["from_region"] == middle  # the only owned region that can reach it


def test_with_several_coasts_to_sail_from_the_lowest_numbered_is_used() -> None:
    cells = np.zeros((20, 24), dtype=np.uint8)
    cells[:, 0:10] = PLAINS  # tall left island: two regions (top and bottom), both on the coast
    cells[5:15, 14:24] = PLAINS  # right island facing the middle of the tall one: both halves
    ctx = make_ctx(
        cells,
        target=100,
        peoples=(make_people("a", ambition=1.0, seafaring=1.0),),
        params=SimParams(sea_settlement_chance=1.0, sea_gap_effect=0.0),
    )
    left = sorted(r.id for r in ctx.regions.regions_on_landmass(0))
    (right,) = (r.id for r in ctx.regions.regions_on_landmass(1))
    assert len(left) == 2
    assert all(right in ctx.sea[r] for r in left)
    for seed in range(20):
        engine = _Engine(ctx, random.Random(seed), 0.0, 100.0)
        engine.state.apply(make_event(K.FOUNDING, ("a",), region=left[1], population=500))
        engine.state.apply(make_event(K.EXPANSION, ("a",), region=left[0]))
        engine._try_sea_settlement("a", 1.0)  # pyright: ignore[reportPrivateUsage]
        voyage = next(e for e in reversed(engine.events) if e.kind == K.EXPANSION)
        assert voyage.region == right
        assert voyage.payload["from_region"] == left[0]


def test_a_people_that_sails_does_not_also_declare_war_that_turn() -> None:
    cells = np.zeros((10, 34), dtype=np.uint8)
    cells[:, :20] = PLAINS  # left island: a's shore region and a rival's inland region
    cells[:, 24:] = PLAINS  # right island: free
    peoples = (
        make_people(
            "a",
            belligerence=1.0,
            martial=1.0,
            ambition=1.0,
            seafaring=1.0,
            sociability=0.0,
            mercantilism=0.0,
            honor=0.0,
        ),
        make_people("rival"),
    )
    ctx = make_ctx(
        cells,
        target=100,
        peoples=peoples,
        params=SimParams(sea_settlement_chance=1.0, war_chance=1.0, sea_gap_effect=0.0),
    )
    right = ctx.regions.regions_on_landmass(ctx.regions.regions[-1].landmass)[0].id
    (shore,) = ctx.sea[right]
    (inland,) = ctx.regions.neighbors[shore]
    sailed = 0
    for seed in range(30):
        engine = _Engine(ctx, random.Random(seed), 0.0, 100.0)
        crowded = 0.9 * ctx.capacity[shore]  # well past the 70% crowding threshold
        engine.state.apply(make_event(K.FOUNDING, ("a",), region=shore, population=crowded))
        engine.state.apply(make_event(K.FOUNDING, ("rival",), region=inland, population=2200))
        engine._act("a", 1.0)  # pyright: ignore[reportPrivateUsage]
        kinds = [(e.kind, e.payload.get("by_sea")) for e in engine.events]
        if (K.EXPANSION, True) in kinds:
            sailed += 1
            assert not any(kind == K.WAR_DECLARED for kind, _ in kinds)
    assert sailed == 30  # sailing is certain here, so the war roll is what the test is about


# ---- naval war ------------------------------


def warlike_islands(sea_range: float) -> SimContext:
    peoples = (
        make_people("a", belligerence=1.0, martial=1.0, ambition=0.0, seafaring=0.0),
        make_people("b", belligerence=1.0, martial=1.0, ambition=0.0, seafaring=0.0),
    )
    return two_islands(peoples=peoples, params=SimParams(sea_range=sea_range, war_chance=1.0))


def test_peoples_on_separate_islands_fight_naval_wars_only_when_boats_can_cross() -> None:
    wars = 0
    for seed in range(6):
        result = run(warlike_islands(25.0), {"a": 0, "b": 1}, seed=seed, end=1500.0)
        naval = by_sea(result.events, K.WAR_DECLARED)
        wars += len(naval)
        assert len(naval) == len([e for e in result.events if e.kind == K.WAR_DECLARED])
        assert all("across the sea" in e.text for e in naval)
        check_history(warlike_islands(25.0), result, 0.0, 1500.0)
    assert wars > 3
    for seed in range(3):
        isolated = run(warlike_islands(0.0), {"a": 0, "b": 1}, seed=seed, end=1500.0)
        assert not [e for e in isolated.events if e.kind == K.WAR_DECLARED]


def test_a_naval_victory_can_take_land_across_the_water() -> None:
    crossed = 0
    for seed in range(30):
        peoples = (
            make_people("a", belligerence=1.0, martial=1.0, ambition=0.0, seafaring=0.0),
            make_people("b", belligerence=1.0, martial=1.0, ambition=0.0, seafaring=0.0),
        )
        cells = np.zeros((10, 24), dtype=np.uint8)
        cells[:, :10] = PLAINS
        cells[:, 14:] = PLAINS
        ctx = make_ctx(cells, target=25, peoples=peoples, params=SimParams(war_chance=1.0))
        left = ctx.regions.regions_on_landmass(0)
        right = ctx.regions.regions_on_landmass(1)
        homes = {"a": left[0].id, "b": right[0].id}
        result = run(ctx, homes, seed=seed, end=1500.0)
        check_history(ctx, result, 0.0, 1500.0)
        for i, e in enumerate(result.events):
            taken = e.payload.get("regions_taken")
            if e.kind == K.WAR_ENDED and isinstance(taken, list) and taken:
                before = replay(ctx, result.events[:i], 0.0)
                after = replay(ctx, result.events[: i + 1], 0.0)
                winner_landmasses = {
                    ctx.regions.regions[r].landmass
                    for r in before.regions_of[str(e.payload["winner"])]
                }
                for region in taken:
                    assert isinstance(region, int)
                    assert after.owner[region] == e.payload["winner"]
                    if ctx.regions.regions[region].landmass not in winner_landmasses:
                        crossed += 1
    assert crossed > 0


def test_land_rivals_are_preferred_over_rivals_across_the_sea() -> None:
    cells = np.zeros((10, 34), dtype=np.uint8)
    cells[:, :20] = PLAINS  # left island: two land-adjacent regions
    cells[:, 24:] = PLAINS  # right island: one region, 4 water columns away
    peoples = (
        make_people("a", belligerence=1.0, martial=1.0),
        make_people("land"),
        make_people("sea"),
    )
    ctx = make_ctx(cells, target=100, peoples=peoples)
    right = ctx.regions.regions_on_landmass(ctx.regions.regions[-1].landmass)
    assert len(right) == 1
    sea_region = right[0].id
    (shore,) = ctx.sea[sea_region]  # the left-island region facing the water
    (inland,) = ctx.regions.neighbors[shore]

    picks = {"land": 0, "sea": 0}
    for seed in range(400):
        engine = _Engine(ctx, random.Random(seed), 0.0, 100.0)
        for pid, region in (("a", shore), ("land", inland), ("sea", sea_region)):
            engine.state.apply(make_event(K.FOUNDING, (pid,), region=region, population=500))
        engine._maybe_declare_war("a", 1.0)  # pyright: ignore[reportPrivateUsage]
        picks[engine.events[-1].actors[1]] += 1
    land_share = picks["land"] / 400
    assert 0.65 < land_share < 0.83  # 1 : 0.35 weighting -> about 0.74


def test_a_victor_takes_the_region_that_faces_it_across_the_water_first() -> None:
    cells = np.zeros((10, 34), dtype=np.uint8)
    cells[:, :20] = PLAINS  # left island: a shore region and an inland region
    cells[:, 24:] = PLAINS  # right island: one region, across 4 water columns
    peoples = (make_people("winner"), make_people("loser"))
    ctx = make_ctx(cells, target=100, peoples=peoples)
    right = ctx.regions.regions_on_landmass(ctx.regions.regions[-1].landmass)
    (shore,) = ctx.sea[right[0].id]
    (inland,) = ctx.regions.neighbors[shore]
    for seed in range(40):
        engine = _Engine(ctx, random.Random(seed), 0.0, 100.0)
        engine.state.apply(make_event(K.FOUNDING, ("winner",), region=right[0].id, population=500))
        engine.state.apply(make_event(K.FOUNDING, ("loser",), region=shore, population=500))
        engine.state.apply(make_event(K.EXPANSION, ("loser",), region=inland))
        taken = engine._take_regions("winner", "loser", 0.5)  # pyright: ignore[reportPrivateUsage]
        assert taken == [shore]  # the coast facing the winner, not the far inland one


# ---- parameters ------------------------------


@pytest.mark.parametrize(
    "bad",
    [
        {"sea_range": -1.0},
        {"sea_range": 5000.0},
        {"sea_range": float("nan")},
        {"sea_settlement_chance": 1.5},
        {"sea_settlement_chance": -0.1},
    ],
)
def test_sea_parameters_are_bounded(bad: dict[str, float]) -> None:
    with pytest.raises(ValidationError):
        SimParams(**cast("dict[str, Any]", bad))


def test_sea_parameters_default_to_a_modest_range() -> None:
    params = SimParams()
    assert params.sea_range == 25.0
    assert params.sea_settlement_chance == 0.3


def test_nobody_sails_to_a_coast_that_lies_in_ruins() -> None:
    params = SimParams(sea_settlement_chance=1.0, sea_gap_effect=0.0)
    ctx = two_islands(peoples=(make_people("a", ambition=1.0, seafaring=1.0),), params=params)
    for seed in range(10):
        engine = _Engine(ctx, random.Random(seed), 0.0, 100.0)
        engine.state.apply(make_event(K.FOUNDING, ("a",), region=0, population=500))
        targets = sorted(ctx.sea[0])
        assert targets
        engine.state.ruined_until.update(dict.fromkeys(targets, 50.0))
        assert not engine._try_sea_settlement("a", 1.0)  # pyright: ignore[reportPrivateUsage]
        assert not engine.events
        assert engine._try_sea_settlement("a", 50.0)  # pyright: ignore[reportPrivateUsage]


# ---- wide water is harder to cross ------------------------------------------------------------


def sailings(gap: int, effect: float, seeds: int = 200) -> int:
    params = SimParams(sea_settlement_chance=0.5, sea_gap_effect=effect)
    count = 0
    for seed in range(seeds):
        ctx = two_islands(gap, params=params, peoples=(make_people("a", seafaring=1.0),))
        engine = _Engine(ctx, random.Random(seed), 0.0, 1000.0)
        engine.state.apply(make_event(K.FOUNDING, ("a",), region=0, population=500))
        count += engine._try_sea_settlement("a", 1.0)  # pyright: ignore[reportPrivateUsage]
    return count


def test_gap_ease_is_exactly_one_when_off_and_falls_with_the_width_when_on() -> None:
    for effect, expected in ((0.0, 1.0), (1.0, None)):
        ctx = two_islands(2, params=SimParams(sea_gap_effect=effect), peoples=(make_people("a"),))
        engine = _Engine(ctx, random.Random(0), 0.0, 1000.0)
        last = len(ctx.regions.regions) - 1
        ease = engine._gap_ease(0, last)  # pyright: ignore[reportPrivateUsage]
        if expected is not None:
            assert ease == expected
        else:
            gap = ctx.sea_gap[(0, last)]
            assert ease == pytest.approx(1 / (1 + gap / ctx.params.sea_range))
            assert engine._gap_ease(last, 0) == ease  # pyright: ignore[reportPrivateUsage]
            assert engine._gap_ease(0, 0) == 1.0  # pyright: ignore[reportPrivateUsage]


def test_a_wider_sea_is_sailed_less_often_and_the_effect_off_changes_nothing() -> None:
    narrow, wide = sailings(1, 1.0), sailings(6, 1.0)
    assert wide < narrow
    assert sailings(1, 0.0) == sailings(6, 0.0), "with the effect off the width does not matter"
    assert sailings(6, 0.0) > wide
