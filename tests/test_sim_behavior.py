"""Statistical behavior of the engine's rules: each test fails if its rule is broken."""

import random
import statistics

import pytest

from mapsimulation.model import TRAIT_FIELDS, Event, SimParams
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
    attacker_martial: float = 0.5,
    attacker_belligerence: float = 0.5,
    attacker_favor: float = 0.0,
    regions_each: int = 2,
) -> dict[str, object]:
    """Resolve one war between two bordering peoples; return the war_ended payload."""
    events = duel_events(
        attacker_pop,
        defender_pop,
        seed,
        params=params,
        attacker_martial=attacker_martial,
        attacker_belligerence=attacker_belligerence,
        attacker_favor=attacker_favor,
        regions_each=regions_each,
    )
    return dict(next(e for e in events if e.kind == K.WAR_ENDED).payload)


def duel_events(
    attacker_pop: float,
    defender_pop: float,
    seed: int,
    *,
    params: SimParams | None = None,
    attacker_martial: float = 0.5,
    attacker_belligerence: float = 0.5,
    attacker_favor: float = 0.0,
    regions_each: int = 2,
) -> list[Event]:
    """Resolve one war between two bordering peoples of the given populations."""
    a = make_people(
        "a", belligerence=attacker_belligerence, martial=attacker_martial, favor=attacker_favor
    )
    b = make_people("b", belligerence=0.5, martial=0.5)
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


def test_martial_skill_adds_strength() -> None:
    meek = attacker_win_rate(500, 500, attacker_martial=0.0)
    skilled = attacker_win_rate(500, 500, attacker_martial=1.0)
    assert skilled > meek + 0.3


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


def test_belligerence_adds_no_strength() -> None:
    """Eagerness to start wars is not skill at winning them."""
    calm = attacker_win_rate(500, 500, attacker_belligerence=0.0)
    fierce = attacker_win_rate(500, 500, attacker_belligerence=1.0)
    assert abs(fierce - calm) < 0.12


def expansions(
    ambition: float, seeds: range, years: float = 150.0, seafaring: float = 0.5
) -> float:
    counts: list[int] = []
    for seed in seeds:
        ctx = make_ctx(
            width=30,
            height=20,
            peoples=(make_people("a", ambition=ambition, seafaring=seafaring),),
        )
        homes = assign_homes(tuple(ctx.peoples.values()), ctx, random.Random(seed))
        result = simulate(ctx, homes, rng=random.Random(seed), start=0.0, end=years)
        counts.append(sum(e.kind == K.EXPANSION for e in result.events))
    return statistics.mean(counts)


def test_ambitious_peoples_grow_faster() -> None:
    assert expansions(1.0, range(20)) > 1.5 * expansions(0.0, range(20))


def test_seafaring_does_not_change_expansion_over_land() -> None:
    sailors, landlubbers = (
        expansions(0.7, range(20), seafaring=1.0),
        expansions(0.7, range(20), seafaring=0.0),
    )
    assert sailors == landlubbers  # same seeds, and no water to sail across


def wars(ctx: SimContext, seeds: range, years: float) -> list[int]:
    counts: list[int] = []
    for seed in seeds:
        homes = assign_homes(tuple(ctx.peoples.values()), ctx, random.Random(seed))
        result: SimResult = simulate(ctx, homes, rng=random.Random(seed), start=0.0, end=years)
        counts.append(sum(e.kind == K.WAR_DECLARED for e in result.events))
    return counts


def mean_wars(**traits: float) -> float:
    peoples = tuple(make_people(f"p{i}", **traits) for i in range(4))
    ctx = make_ctx(width=30, height=20, target=40, peoples=peoples)
    return statistics.mean(wars(ctx, range(10), 600.0))


def test_belligerence_drives_war_frequency() -> None:
    calm, fierce = mean_wars(belligerence=0.2), mean_wars(belligerence=0.9)
    assert fierce > 2 * calm


def test_martial_skill_does_not_start_wars() -> None:
    """Skill at fighting is not the wish to fight: it leaves how often wars begin alone."""
    untrained, veteran = mean_wars(martial=0.0), mean_wars(martial=1.0)
    assert veteran < 1.6 * untrained
    assert untrained < 1.6 * veteran


def test_weaker_neighbors_are_targeted_more_often() -> None:
    """With one big and one small rival adjacent, the small one is attacked more."""
    big_targets = 0
    small_targets = 0
    for seed in range(TRIALS):
        peoples = (
            make_people("a", belligerence=1.0, martial=1.0),
            make_people("big"),
            make_people("small"),
        )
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
    peoples = tuple(make_people(f"p{i}", belligerence=0.5, martial=0.5) for i in range(5))
    ctx = make_ctx(width=40, height=30, target=50, peoples=peoples)
    per_century = [c / 10 for c in wars(ctx, range(10), 1000.0)]
    mean = statistics.mean(per_century)
    assert 0.3 <= mean <= 3.0, f"{mean:.2f} wars per century"


def pace_decisions(**traits: float) -> int:
    ctx = make_ctx(peoples=(make_people("a", **traits),))
    engine = _Engine(ctx, random.Random(0), 0.0, 1.0)
    engine.state.apply(make_event(K.FOUNDING, ("a",), region=0, population=50))
    for _ in range(2000):
        engine._schedule_action("a", 0.0)  # pyright: ignore[reportPrivateUsage]
    return sum(1 for item in engine.queue if item.time < 8.0)


def test_ambition_sets_the_pace_of_decisions() -> None:
    def pace(ambition: float) -> int:  # every other axis is held at the opposite value
        others = {f: 1.0 - ambition for f in TRAIT_FIELDS if f != "ambition"}
        return pace_decisions(ambition=ambition, **others)

    assert pace(1.0) > 1.8 * pace(0.0)  # 1.5x vs 0.5x rate => ~3x


@pytest.mark.parametrize("axis", [f for f in TRAIT_FIELDS if f != "ambition"])
def test_no_other_axis_changes_the_pace_of_decisions(axis: str) -> None:
    assert pace_decisions(**{axis: 0.0}) == pace_decisions(**{axis: 1.0})


@pytest.mark.parametrize("seed", range(3))
def test_unwinnable_war_for_a_dwarf_ends_it_as_the_loser(seed: int) -> None:
    payload = duel(30, 5000, seed, params=SimParams(stalemate_chance=0.0))
    assert payload["winner"] == "b"


# ---- plot armor (People.favor) --------------------------------------------------------------


def test_a_favoured_people_wins_more_wars() -> None:
    plain = attacker_win_rate(500, 500)
    favoured = attacker_win_rate(500, 500, attacker_favor=1.0)
    assert favoured > plain + 0.2


def test_favour_is_neutral_at_zero() -> None:
    # (identical dice, identical result: favour 0 must not move a single draw)
    for seed in range(20):
        assert duel(500, 500, seed) == duel(500, 500, seed, attacker_favor=0.0)


def test_a_favoured_people_loses_fewer_people_in_a_war() -> None:
    def mean_loss(favor: float) -> float:
        losses: list[float] = []
        for seed in range(TRIALS):
            payload = duel(
                500, 500, seed, params=SimParams(stalemate_chance=1.0), attacker_favor=favor
            )
            casualties: dict[str, float] = payload["casualties"]  # type: ignore[assignment]
            losses.append(casualties["a"])
        return statistics.mean(losses)

    assert mean_loss(1.0) < 0.6 * mean_loss(0.0)  # (half, up to the dice)


def test_casualties_in_a_disaster_are_lightened_by_favour() -> None:
    a = make_people("a", favor=1.0)
    b = make_people("b")
    engine = _Engine(make_ctx(peoples=(a, b)), random.Random(0), 0.0, 100.0)
    assert engine._sheltered({"a": 0.4, "b": 0.4}) == {"a": 0.2, "b": 0.4}  # pyright: ignore[reportPrivateUsage]


def test_a_favoured_people_settles_free_land_sooner() -> None:
    def regions_held(favor: float) -> float:
        held: list[int] = []
        for seed in range(40):
            p = make_people("a", ambition=0.5, belligerence=0.0, favor=favor)
            ctx = make_ctx(width=60, height=4, target=8, peoples=(p,))
            result = simulate(ctx, {"a": 0}, rng=random.Random(seed), start=0.0, end=80.0)
            held.append(sum(owner == "a" for owner in result.state.owner))
        return statistics.mean(held)

    assert regions_held(1.0) > regions_held(0.0)
