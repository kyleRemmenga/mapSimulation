"""Statistical behavior of the engine's rules: each test fails if its rule is broken."""

import random
import statistics

import pytest

from mapsimulation.model import Event, SimParams
from mapsimulation.model import EventKind as K
from mapsimulation.sim.engine import SimResult, _Engine, _Scheduled, simulate  # pyright: ignore[reportPrivateUsage]
from mapsimulation.sim.setup import assign_homes
from mapsimulation.sim.state import SimContext, pair_key
from sim_helpers import make_ctx, make_event, make_people

TRIALS = 300


def duel(
    attacker_pop: float,
    defender_pop: float,
    seed: int,
    *,
    params: SimParams | None = None,
    attacker_aggression: float = 0.5,
    regions_each: int = 2,
) -> dict[str, object]:
    """Resolve one war between two bordering peoples; return the war_ended payload."""
    events = duel_events(
        attacker_pop,
        defender_pop,
        seed,
        params=params,
        attacker_aggression=attacker_aggression,
        regions_each=regions_each,
    )
    return dict(next(e for e in events if e.kind == K.WAR_ENDED).payload)


def duel_events(
    attacker_pop: float,
    defender_pop: float,
    seed: int,
    *,
    params: SimParams | None = None,
    attacker_aggression: float = 0.5,
    regions_each: int = 2,
) -> list[Event]:
    """Resolve one war between two bordering peoples of the given populations."""
    a = make_people("a", aggression=attacker_aggression)
    b = make_people("b", aggression=0.5)
    # a strip of regions, so the two sides' holdings meet at one border
    ctx = make_ctx(width=120, height=4, target=32, peoples=(a, b), params=params)
    strip = sorted(ctx.regions.regions, key=lambda r: r.centroid[0])
    assert len(strip) >= 2 * regions_each
    engine = _Engine(ctx, random.Random(seed), 0.0, 100.0)
    mine, theirs = strip[:regions_each], strip[regions_each : 2 * regions_each]
    engine.state.apply(make_event(K.FOUNDING, ("a",), region=mine[-1].id, population=attacker_pop))
    engine.state.apply(make_event(K.FOUNDING, ("b",), region=theirs[0].id, population=defender_pop))
    for region in mine[:-1]:
        engine.state.apply(make_event(K.EXPANSION, ("a",), region=region.id))
    for region in theirs[1:]:
        engine.state.apply(make_event(K.EXPANSION, ("b",), region=region.id))
    engine.state.apply(make_event(K.WAR_DECLARED, ("a", "b"), time=0.0))
    engine._resolve(  # pyright: ignore[reportPrivateUsage]
        _Scheduled(0.0, 1, "resolve", war=pair_key("a", "b"), war_started=0.0)
    )
    return engine.events


def attacker_win_rate(attacker_pop: float, defender_pop: float, **kwargs: object) -> float:
    wins = 0
    decided = 0
    for seed in range(TRIALS):
        outcome = duel(attacker_pop, defender_pop, seed, **kwargs)["outcome"]  # type: ignore[arg-type]
        if outcome != "stalemate":
            decided += 1
            wins += outcome == "attacker_victory"
    return wins / decided


def test_the_stronger_side_usually_wins() -> None:
    assert attacker_win_rate(900, 300) > 0.8
    assert attacker_win_rate(300, 900) < 0.2


def test_equal_sides_are_roughly_even_but_defenders_get_a_bonus() -> None:
    rate = attacker_win_rate(500, 500)
    assert 0.2 < rate < 0.5  # defender_bonus 1.2 tilts toward the defender, not decisively


def test_a_bigger_defender_bonus_helps_defenders() -> None:
    low = attacker_win_rate(500, 500, params=SimParams(defender_bonus=1.0))
    high = attacker_win_rate(500, 500, params=SimParams(defender_bonus=2.0))
    assert high < low - 0.15


def test_aggression_adds_strength() -> None:
    meek = attacker_win_rate(500, 500, attacker_aggression=0.0)
    fierce = attacker_win_rate(500, 500, attacker_aggression=1.0)
    assert fierce > meek + 0.3


def test_stalemate_rate_matches_the_parameter() -> None:
    stalemates = sum(duel(500, 500, s)["outcome"] == "stalemate" for s in range(TRIALS))
    assert 0.08 < stalemates / TRIALS < 0.25  # SimParams default is 0.15
    none = sum(
        duel(500, 500, s, params=SimParams(stalemate_chance=0.0))["outcome"] == "stalemate"
        for s in range(100)
    )
    assert none == 0


def test_losers_suffer_more_than_winners() -> None:
    loser_loss: list[float] = []
    winner_loss: list[float] = []
    for seed in range(TRIALS):
        payload = duel(500, 500, seed, params=SimParams(stalemate_chance=0.0))
        casualties: dict[str, float] = payload["casualties"]  # type: ignore[assignment]
        loser_loss.append(casualties[str(payload["loser"])])
        winner_loss.append(casualties[str(payload["winner"])])
    assert 0.3 < statistics.mean(loser_loss) < 0.4  # uniform(0.2, 0.5)
    assert 0.1 < statistics.mean(winner_loss) < 0.2  # uniform(0.05, 0.25)
    assert min(loser_loss) >= 0.2
    assert max(winner_loss) <= 0.25


def test_overwhelming_victors_take_more_land_than_narrow_ones() -> None:
    def mean_taken(attacker_pop: float) -> float:
        taken = [
            len(duel(attacker_pop, 500, s, params=SimParams(stalemate_chance=0.0))["regions_taken"])  # type: ignore[arg-type]
            for s in range(TRIALS)
        ]
        return statistics.mean(taken)

    assert mean_taken(5000) >= mean_taken(500)


def expansions(expansionism: float, seeds: range, years: float = 150.0) -> float:
    counts: list[int] = []
    for seed in seeds:
        ctx = make_ctx(width=30, height=20, peoples=(make_people("a", expansionism=expansionism),))
        homes = assign_homes(tuple(ctx.peoples.values()), ctx, random.Random(seed))
        result = simulate(ctx, homes, rng=random.Random(seed), start=0.0, end=years)
        counts.append(sum(e.kind == K.EXPANSION for e in result.events))
    return statistics.mean(counts)


def test_expansionist_peoples_grow_faster() -> None:
    assert expansions(1.0, range(20)) > 1.5 * expansions(0.0, range(20))


def wars(ctx: SimContext, seeds: range, years: float) -> list[int]:
    counts: list[int] = []
    for seed in seeds:
        homes = assign_homes(tuple(ctx.peoples.values()), ctx, random.Random(seed))
        result: SimResult = simulate(ctx, homes, rng=random.Random(seed), start=0.0, end=years)
        counts.append(sum(e.kind == K.WAR_DECLARED for e in result.events))
    return counts


def test_aggression_drives_war_frequency() -> None:
    def mean_wars(aggression: float) -> float:
        peoples = tuple(make_people(f"p{i}", aggression=aggression) for i in range(4))
        ctx = make_ctx(width=30, height=20, target=40, peoples=peoples)
        return statistics.mean(wars(ctx, range(10), 600.0))

    calm, fierce = mean_wars(0.2), mean_wars(0.9)
    assert fierce > 2 * calm


def test_diplomacy_reduces_war() -> None:
    def mean_wars(diplomacy: float) -> float:
        peoples = tuple(make_people(f"p{i}", aggression=0.9, diplomacy=diplomacy) for i in range(4))
        ctx = make_ctx(width=30, height=20, target=40, peoples=peoples)
        return statistics.mean(wars(ctx, range(10), 600.0))

    assert mean_wars(1.0) < mean_wars(0.0)


def test_weaker_neighbors_are_targeted_more_often() -> None:
    """With one big and one small rival adjacent, the small one is attacked more."""
    big_targets = 0
    small_targets = 0
    for seed in range(TRIALS):
        peoples = (make_people("a", aggression=1.0), make_people("big"), make_people("small"))
        ctx = make_ctx(width=24, height=12, target=24, peoples=peoples)
        engine = _Engine(ctx, random.Random(seed), 0.0, 100.0)
        engine.state.apply(make_event(K.FOUNDING, ("a",), region=0, population=500))
        neighbors = sorted(ctx.regions.neighbors_of(0))
        assert len(neighbors) >= 2
        engine.state.apply(make_event(K.FOUNDING, ("big",), region=neighbors[0], population=4000))
        engine.state.apply(make_event(K.FOUNDING, ("small",), region=neighbors[1], population=100))
        engine._maybe_declare_war("a", 1.0)  # pyright: ignore[reportPrivateUsage]
        target = engine.events[-1].actors[1]
        big_targets += target == "big"
        small_targets += target == "small"
    assert small_targets > 3 * big_targets


def test_default_parameters_give_a_war_every_so_often_not_constantly() -> None:
    """Calibration guard: ~5 peoples on a mid-size map over 1000 years."""
    peoples = tuple(make_people(f"p{i}", aggression=0.5) for i in range(5))
    ctx = make_ctx(width=40, height=30, target=50, peoples=peoples)
    per_century = [c / 10 for c in wars(ctx, range(10), 1000.0)]
    mean = statistics.mean(per_century)
    assert 0.3 <= mean <= 3.0, f"{mean:.2f} wars per century"


def test_action_pace_scales_with_traits() -> None:
    def decisions(expansionism: float, aggression: float) -> int:
        ctx = make_ctx(
            peoples=(make_people("a", expansionism=expansionism, aggression=aggression),)
        )
        engine = _Engine(ctx, random.Random(0), 0.0, 1.0)
        engine.state.apply(make_event(K.FOUNDING, ("a",), region=0, population=50))
        for _ in range(2000):
            engine._schedule_action("a", 0.0)  # pyright: ignore[reportPrivateUsage]
        return sum(1 for item in engine.queue if item.time < 8.0)

    assert decisions(1.0, 1.0) > 1.8 * decisions(0.0, 0.0)  # 1.5x vs 0.5x rate => ~3x


@pytest.mark.parametrize("seed", range(3))
def test_unwinnable_war_for_a_dwarf_ends_it_as_the_loser(seed: int) -> None:
    payload = duel(30, 5000, seed, params=SimParams(stalemate_chance=0.0))
    assert payload["winner"] == "b"
