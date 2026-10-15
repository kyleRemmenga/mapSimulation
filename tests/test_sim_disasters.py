"""Natural disasters and cataclysms: reducer rules and engine behavior."""

import itertools
import random
from collections import Counter
from typing import Any, cast

import numpy as np
import pytest

from mapsimulation.history import people_log
from mapsimulation.mapgrid import Terrain
from mapsimulation.model import Event, EventKind, SimParams
from mapsimulation.sim.engine import _Engine, _Scheduled, simulate  # pyright: ignore[reportPrivateUsage]
from mapsimulation.sim.setup import assign_homes
from mapsimulation.sim.state import (
    DISASTER_TYPES,
    InvalidEventError,
    SimContext,
    WorldState,
    pair_key,
)
from sim_helpers import make_ctx, make_event, make_people
from test_sim_engine import check_history

K = EventKind


def ctx_for(
    ids: str = "abc", *, width: int = 40, height: int = 10, target: int = 40, **params: float
) -> SimContext:
    peoples = tuple(make_people(pid, sociability=0.5, mercantilism=0.5, honor=0.5) for pid in ids)
    return make_ctx(
        width=width,
        height=height,
        target=target,
        peoples=peoples,
        params=SimParams(**cast("dict[str, Any]", params)),
        disasters=True,
    )


def fresh() -> WorldState:
    state = WorldState(ctx_for(), 0.0)
    for i, pid in enumerate("abc"):
        state.apply(make_event(K.FOUNDING, (pid,), region=i, population=500))
    return state


def disaster(
    actors: tuple[str, ...] = ("a",),
    *,
    time: float = 10.0,
    region: int | None = 0,
    **payload: object,
) -> Event:
    base: dict[str, object] = {"type": "flood", "severity": 0.5, "regions": [0]}
    base.update(payload)
    return Event(
        id=f"d{next(_ids)}",
        time=time,
        kind=K.DISASTER,
        actors=actors,
        region=region,
        payload=base,  # type: ignore[arg-type]
    )


_ids = itertools.count(1)


# ---- reducer --------------------------------


def test_a_disaster_kills_part_of_a_population_and_ruins_land() -> None:
    state = fresh()
    grown = state.population_at("a", 10.0)
    state.apply(disaster(casualties={"a": 0.4}, lost_regions=[0]))
    assert state.peoples["a"].population == pytest.approx(grown * 0.6)
    assert state.peoples["a"].as_of == 10.0
    assert state.owner[0] is None  # the region is ruined and unowned
    assert state.regions_of["a"] == set()
    # the land can be resettled afterwards by anyone
    state.apply(make_event(K.EXPANSION, ("b",), time=11.0, region=0))
    assert state.owner[0] == "b"


def test_a_disaster_commits_growth_at_the_old_capacity_before_land_is_lost() -> None:
    state = fresh()
    state.apply(make_event(K.EXPANSION, ("a",), time=1.0, region=5))
    expected = state.population_at("a", 50.0) * 0.8
    state.apply(
        disaster(time=50.0, region=0, regions=[0, 5], casualties={"a": 0.2}, lost_regions=[5])
    )
    assert state.peoples["a"].population == pytest.approx(expected)
    assert state.capacity_of("a") == pytest.approx(state.ctx.capacity[0])


def test_peoples_without_a_casualty_entry_are_untouched_and_empty_disasters_are_legal() -> None:
    state = fresh()
    before = state.population_at("b", 10.0)
    state.apply(disaster(("a", "b"), casualties={"a": 0.1}))
    assert state.peoples["b"].population == pytest.approx(before)
    state.apply(disaster((), time=11.0, region=9, regions=[9], type="meteor", severity=0.9))
    assert state.now == 11.0


def test_a_minimal_plague_payload_is_valid() -> None:
    state = fresh()
    plague = Event(
        id="p1",
        time=5.0,
        kind=K.DISASTER,
        actors=("a", "b"),
        region=0,
        payload={"type": "plague", "severity": 0.3, "casualties": {"a": 0.2, "b": 0.1}},
    )
    before = state.population_at("a", 5.0)
    state.apply(plague)
    assert state.peoples["a"].population == pytest.approx(before * 0.8)


@pytest.mark.parametrize(
    ("changes", "match"),
    [
        ({"region": None}, "needs an epicentre"),
        ({"region": 9999}, "needs an epicentre"),
        ({"type": "tsunami"}, "type must be one of"),
        ({"type": 5}, "type must be one of"),
        ({"severity": 1.5}, "severity must be between"),
        ({"severity": -0.1}, "severity must be between"),
        ({"severity": "high"}, "severity must be a number"),
        ({"severity": True}, "severity must be a number"),
        ({"regions": [0, 0]}, "duplicate regions"),
        ({"regions": [9999]}, "regions must exist"),
        ({"regions": "all"}, "regions must be a list"),
        ({"lost_regions": [4]}, "lost_regions must be among"),
        ({"lost_regions": [1], "regions": [0, 1]}, "loses region 1 but is not an actor"),
        ({"casualties": [0.1]}, "casualties must be an object"),
        ({"casualties": {"a": 1.0}}, "invalid casualty"),
        ({"casualties": {"a": -0.5}}, "invalid casualty"),
        ({"casualties": {"c": 0.1}}, "invalid casualty"),
        ({"casualties": {"a": "lots"}}, "must be a number"),
        ({"ruins": [0]}, "ruins must be an object"),
        ({"ruins": {"7": 70.0}}, "ruins must be among the regions hit"),
        ({"ruins": {"zero": 70.0}}, "ruins must be among the regions hit"),
        ({"ruins": {"9" * 5000: 70.0}}, "ruins must be among the regions hit"),
        ({"ruins": {"\u0663": 70.0}}, "ruins must be among the regions hit"),
        ({"ruins": {"00": 70.0}}, "ruins must be among the regions hit"),
        ({"ruins": {"-1": 70.0}}, "ruins must be among the regions hit"),
        ({"ruins": {"0": "soon"}}, "must be a number"),
        ({"ruins": {"0": 10.0}}, "must recover after the disaster"),
        ({"ruins": {"1": 70.0}, "regions": [0, 1], "lost_regions": [0]}, "every lost region"),
    ],
)
def test_disaster_validation(changes: dict[str, object], match: str) -> None:
    state = fresh()
    before = state.snapshot()
    region = changes.pop("region", 0)
    with pytest.raises(InvalidEventError, match=match):
        state.apply(disaster(region=region, **changes))  # type: ignore[arg-type]
    assert state.snapshot() == before  # a rejected event changes nothing


def test_only_living_known_peoples_can_be_hit() -> None:
    state = fresh()
    state.apply(make_event(K.EXTINCTION, ("c",), time=2.0))
    for actor in ("c", "ghost"):
        with pytest.raises(InvalidEventError, match="not a living"):
            state.apply(disaster((actor,), time=3.0))


def test_every_disaster_type_is_accepted() -> None:
    for i, kind in enumerate(DISASTER_TYPES):
        state = fresh()
        state.apply(disaster(type=kind, severity=0.3, casualties={"a": 0.05}, time=1.0 + i))


# ---- blast zones --------------------------------


def engine_for(ctx: SimContext, seed: int = 0) -> _Engine:
    return _Engine(ctx, random.Random(seed), 0.0, 5000.0)


def test_blast_zones_grow_from_the_epicentre_and_respect_their_size() -> None:
    ctx = ctx_for(width=60, height=30, target=40)
    engine = engine_for(ctx)
    n = len(ctx.regions.regions)
    centre = 3
    assert engine._blast_zone(centre, 1) == [centre]  # pyright: ignore[reportPrivateUsage]
    for size in (2, 5, 9):
        zone = engine._blast_zone(centre, size)  # pyright: ignore[reportPrivateUsage]
        assert len(zone) == size
        assert centre in zone
        assert zone == sorted(zone)
    assert len(engine._blast_zone(centre, 10**6)) == n  # pyright: ignore[reportPrivateUsage]
    # the first ring is the epicentre's direct neighbours
    ring = engine._blast_zone(centre, 1 + len(ctx.regions.neighbors[centre]))  # pyright: ignore[reportPrivateUsage]
    assert set(ring) == {centre} | ctx.regions.neighbors[centre]


def test_a_blast_cannot_cross_open_water() -> None:
    cells = np.zeros((10, 24), dtype=np.uint8)
    cells[:, :10] = int(Terrain.PLAINS)
    cells[:, 14:] = int(Terrain.PLAINS)
    ctx = make_ctx(cells, target=100, peoples=(make_people("a"),), disasters=True)
    zone = engine_for(ctx)._blast_zone(0, 99)  # pyright: ignore[reportPrivateUsage]
    assert {ctx.regions.regions[r].landmass for r in zone} == {ctx.regions.regions[0].landmass}


def test_a_meteor_is_a_bigger_share_of_the_map_than_the_worst_ordinary_disaster() -> None:
    ctx = ctx_for("a", width=100, height=30, target=30)
    n = len(ctx.regions.regions)

    def hit(kind: str, severity: float) -> int:
        engine = engine_for(ctx)
        engine.state.apply(make_event(K.FOUNDING, ("a",), region=n // 2, population=500))
        engine.strike(10.0, kind, n // 2, severity)
        regions = last_disaster(engine).payload["regions"]
        assert isinstance(regions, list)
        return len(regions)  # pyright: ignore[reportUnknownArgumentType]

    ordinary, meteor = hit("flood", 1.0), hit("meteor", 1.0)
    assert ordinary <= 1 + int(0.12 * n)
    assert meteor <= 1 + int(0.30 * n)
    assert meteor > ordinary


# ---- strikes --------------------------------


def last_disaster(engine: _Engine) -> Event:
    """The most recent disaster (a ruined only-region also produces an extinction after it)."""
    return next(e for e in reversed(engine.events) if e.kind == K.DISASTER)


def populated_engine(ids: str = "a", **params: float) -> tuple[_Engine, int]:
    ctx = ctx_for(ids, width=100, height=30, target=30, **params)
    engine = engine_for(ctx)
    start = len(ctx.regions.regions) // 2
    return engine, start


def test_disasters_on_empty_land_are_not_recorded_but_meteors_always_are() -> None:
    engine, start = populated_engine()
    engine.strike(5.0, "flood", start, 0.9)  # nobody lives there
    assert not engine.events
    engine.strike(5.0, "meteor", start, 0.9)
    (event,) = engine.events
    assert event.actors == ()
    assert event.payload["type"] == "meteor"
    assert event.kind == K.DISASTER


def test_trivial_losses_go_unrecorded() -> None:
    engine, start = populated_engine()
    engine.state.apply(make_event(K.FOUNDING, ("a",), region=start, population=500))
    engine.strike(5.0, "flood", start, 0.01)
    assert not engine.events
    engine.strike(5.0, "flood", start, 0.3)
    assert engine.events


def test_casualties_grow_with_severity_and_with_the_share_of_land_hit() -> None:
    def mean_loss(severity: float, regions_owned: int) -> float:
        total = 0.0
        for seed in range(80):
            ctx = ctx_for("a", width=100, height=30, target=30)
            engine = engine_for(ctx, seed)
            start = len(ctx.regions.regions) // 2
            engine.state.apply(make_event(K.FOUNDING, ("a",), region=start, population=500))
            chain = [start]
            for _ in range(regions_owned - 1):
                nxt = next(n for n in sorted(ctx.regions.neighbors[chain[-1]]) if n not in chain)
                chain.append(nxt)
                engine.state.apply(make_event(K.EXPANSION, ("a",), region=nxt))
            engine.strike(5.0, "flood", start, severity)
            casualties = last_disaster(engine).payload["casualties"] if engine.events else {}
            assert isinstance(casualties, dict)
            loss = casualties.get("a", 0.0)
            assert isinstance(loss, float)
            total += loss
        return total / 80

    assert mean_loss(0.9, 1) > 2 * mean_loss(0.3, 1)
    assert mean_loss(0.3, 1) > mean_loss(0.3, 6)  # a small hit on a big realm hurts less


def test_serious_disasters_ruin_the_epicentre_and_mild_ones_do_not() -> None:
    engine, start = populated_engine()
    engine.state.apply(make_event(K.FOUNDING, ("a",), region=start, population=500))
    engine.strike(5.0, "earthquake", start, 0.3)
    assert last_disaster(engine).payload["lost_regions"] == []
    assert engine.state.owner[start] == "a"
    engine.strike(6.0, "earthquake", start, 0.6)
    assert last_disaster(engine).payload["lost_regions"] == [start]
    assert engine.state.owner[start] is None
    # ruining the only region leaves a landless people, which then dies out
    assert engine.events[-1].kind == K.EXTINCTION


def test_a_meteor_ruins_about_half_of_what_it_hits() -> None:
    ruined = owned_total = 0
    for seed in range(60):
        ctx = ctx_for("a", width=100, height=30, target=30)
        engine = engine_for(ctx, seed)
        start = len(ctx.regions.regions) // 2
        zone = engine._blast_zone(start, 10)  # pyright: ignore[reportPrivateUsage]
        engine.state.apply(make_event(K.FOUNDING, ("a",), region=zone[0], population=500))
        for r in zone[1:]:
            engine.state.apply(make_event(K.EXPANSION, ("a",), region=r))
        engine.strike(5.0, "meteor", start, 0.95)
        payload = last_disaster(engine).payload
        assert isinstance(payload["lost_regions"], list)
        assert set(zone) <= set(payload["regions"])  # type: ignore[arg-type]
        ruined += len(payload["lost_regions"])  # pyright: ignore[reportUnknownArgumentType]
        owned_total += len(zone)
    assert (
        0.4 < ruined / owned_total < 0.75
    )  # each hit region goes with probability 1/2, plus the epicentre


def test_casualties_are_capped_below_total_annihilation() -> None:
    for kind, cap in (("flood", 0.9), ("meteor", 0.97)):
        engine, start = populated_engine()
        engine.state.apply(make_event(K.FOUNDING, ("a",), region=start, population=500))
        engine.strike(5.0, kind, start, 1.0)
        assert engine.events[0].payload["casualties"]["a"] <= cap  # type: ignore[index]


def test_a_people_wiped_out_by_a_disaster_dies_out_and_its_wars_end() -> None:
    ctx = ctx_for("ab", width=60, height=20, target=60, min_viable_population=100.0)
    engine = engine_for(ctx)
    a, b = next((r, n) for r, ns in enumerate(ctx.regions.neighbors) for n in sorted(ns))
    engine.state.apply(make_event(K.FOUNDING, ("a",), region=a, population=300))
    engine.state.apply(make_event(K.FOUNDING, ("b",), region=b, population=1500))
    engine.state.apply(make_event(K.WAR_DECLARED, ("a", "b"), time=1.0))
    engine.strike(5.0, "meteor", a, 0.95)
    kinds = [e.kind for e in engine.events]
    assert kinds[0] == K.DISASTER
    assert K.EXTINCTION in kinds
    assert engine.events[kinds.index(K.EXTINCTION)].actors == ("a",)
    assert not engine.state.wars  # the war died with its combatant
    count = len(engine.events)
    engine._resolve(  # pyright: ignore[reportPrivateUsage]
        _Scheduled(9.0, 1, "resolve", war=pair_key("a", "b"), war_started=1.0)
    )
    assert len(engine.events) == count  # the scheduled ending of that war is simply ignored


def test_disaster_text_names_the_place_and_the_sufferers() -> None:
    engine, start = populated_engine("ab")
    n = len(engine.ctx.regions.regions)
    other = next(iter(sorted(engine.ctx.regions.neighbors[start])))
    engine.state.apply(make_event(K.FOUNDING, ("a",), region=start, population=500))
    engine.state.apply(make_event(K.FOUNDING, ("b",), region=other, population=500))
    engine.strike(5.0, "flood", start, 0.9)
    text = engine.events[0].text
    assert f"{{region:{start}}}" in text
    assert "{people:a}" in text
    assert "catastrophic flood" in text
    assert n > 2


# ---- when and where disasters strike --------------------------------


def recorded_strikes(
    ctx: SimContext, count: int, monkeypatch: pytest.MonkeyPatch
) -> list[tuple[str, int, float]]:
    seen: list[tuple[str, int, float]] = []
    for seed in range(count):
        engine = engine_for(ctx, seed)

        def record(
            time: float,
            kind: str,
            epicentre: int,
            severity: float,
            _seen: list[tuple[str, int, float]] = seen,
        ) -> None:
            _seen.append((kind, epicentre, severity))

        monkeypatch.setattr(engine, "strike", record)
        engine._natural_disaster(1.0)  # pyright: ignore[reportPrivateUsage]
    return seen


def test_disaster_types_follow_the_terrain(monkeypatch: pytest.MonkeyPatch) -> None:
    cells = np.zeros((20, 90), dtype=np.uint8)
    cells[:, 0:30] = int(Terrain.MOUNTAIN)
    cells[:, 30:60] = int(Terrain.DESERT)
    cells[:, 60:90] = int(Terrain.SNOW)
    ctx = make_ctx(
        cells,
        target=120,
        peoples=(make_people("a"),),
        params=SimParams(cataclysm_chance=0.0),
        disasters=True,
    )
    by_terrain: dict[Terrain, Counter[str]] = {}
    for kind, epicentre, _ in recorded_strikes(ctx, 3000, monkeypatch):
        terrain = ctx.regions.regions[epicentre].dominant_terrain
        by_terrain.setdefault(terrain, Counter())[kind] += 1
    assert set(by_terrain[Terrain.MOUNTAIN]) <= {"earthquake", "volcano", "blizzard"}
    assert set(by_terrain[Terrain.SNOW]) <= {"blizzard", "earthquake"}
    assert by_terrain[Terrain.DESERT].most_common(1)[0][0] == "drought"
    assert by_terrain[Terrain.SNOW].most_common(1)[0][0] == "blizzard"


def test_coastal_land_floods_more(monkeypatch: pytest.MonkeyPatch) -> None:
    cells = np.full((30, 60), int(Terrain.PLAINS), dtype=np.uint8)
    cells[0, :] = cells[-1, :] = cells[:, 0] = cells[:, -1] = 0
    ctx = make_ctx(
        cells,
        target=30,
        peoples=(make_people("a"),),
        params=SimParams(cataclysm_chance=0.0),
        disasters=True,
    )
    coastal, inland = Counter[str](), Counter[str]()
    for kind, epicentre, _ in recorded_strikes(ctx, 4000, monkeypatch):
        (coastal if ctx.regions.regions[epicentre].coastal else inland)[kind] += 1
    flood_share_coast = coastal["flood"] / sum(coastal.values())
    flood_share_inland = inland["flood"] / sum(inland.values())
    assert flood_share_coast > 1.3 * flood_share_inland


def test_most_disasters_are_mild_and_cataclysms_follow_their_chance(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    ctx = ctx_for("a", width=60, height=30, target=40)
    strikes = recorded_strikes(ctx, 4000, monkeypatch)
    severities = [s for k, _, s in strikes if k != "meteor"]
    assert sum(s < 0.5 for s in severities) / len(severities) > 0.8
    meteors = [s for k, _, s in strikes if k == "meteor"]
    assert meteors
    assert all(0.8 <= s <= 1.0 for s in meteors)
    share = len(meteors) / len(strikes)
    assert 0.003 < share < 0.025  # cataclysm_chance 0.01

    sure = ctx_for("a", width=60, height=30, target=40, cataclysm_chance=1.0)
    assert {k for k, _, _ in recorded_strikes(sure, 30, monkeypatch)} == {"meteor"}
    never = ctx_for("a", width=60, height=30, target=40, cataclysm_chance=0.0)
    assert "meteor" not in {k for k, _, _ in recorded_strikes(never, 800, monkeypatch)}


def test_disasters_arrive_at_the_configured_rate_and_can_be_switched_off() -> None:
    def scheduled_times(rate: float, seed: int = 0) -> list[float]:
        ctx = ctx_for("a", disaster_rate=rate)
        engine = engine_for(ctx, seed)
        times: list[float] = []
        now = 0.0
        for _ in range(400):
            engine.queue.clear()
            engine._schedule_disaster(now)  # pyright: ignore[reportPrivateUsage]
            if not engine.queue:
                return []
            now = engine.queue[0].time
            times.append(now)
        return times

    assert scheduled_times(0.0) == []
    slow, fast = scheduled_times(2.0), scheduled_times(20.0)
    mean_wait_slow = slow[-1] / len(slow)
    mean_wait_fast = fast[-1] / len(fast)
    assert 40 < mean_wait_slow < 60  # 2 per century -> every 50 years
    assert 4 < mean_wait_fast < 6.5  # 20 per century -> every 5 years


def test_switching_disasters_off_draws_no_random_numbers() -> None:
    ctx = ctx_for("a", disaster_rate=0.0)
    engine = engine_for(ctx)
    before = (engine.rng.getstate(), engine.drng.getstate())
    engine._schedule_disaster(0.0)  # pyright: ignore[reportPrivateUsage]
    assert (engine.rng.getstate(), engine.drng.getstate()) == before
    assert not engine.queue


def test_disasters_use_their_own_random_stream() -> None:
    engine = engine_for(ctx_for("a"))
    main_before = engine.rng.getstate()
    engine._schedule_disaster(0.0)  # pyright: ignore[reportPrivateUsage]
    engine.strike(5.0, "meteor", 0, 0.9)
    assert engine.rng.getstate() == main_before  # nothing disastrous touched the main stream
    assert engine.drng.getstate() != random.Random(0).getstate()


def test_a_rate_too_low_to_fire_does_not_change_the_rest_of_the_history() -> None:
    peoples = tuple(
        make_people(
            f"p{i}", sociability=0.6, mercantilism=0.6, honor=0.6, belligerence=0.6, martial=0.6
        )
        for i in range(6)
    )

    def events(rate: float) -> tuple[Event, ...]:
        ctx = make_ctx(
            width=60,
            height=40,
            target=60,
            peoples=peoples,
            params=SimParams(disaster_rate=rate),
            disasters=True,
        )
        homes = assign_homes(peoples, ctx, random.Random(3))
        return simulate(ctx, homes, rng=random.Random(3), start=0.0, end=500.0).events

    off, almost_off = events(0.0), events(1e-9)
    assert len(off) > 50
    assert off == almost_off  # turning disasters "on" alone reshuffles nothing
    assert events(6.0) != off  # but real disasters do change the world


def test_meteors_are_deadlier_than_the_worst_ordinary_disaster() -> None:
    def mean_loss(kind: str) -> float:
        total = 0.0
        for seed in range(100):
            ctx = ctx_for("a", width=100, height=30, target=30)
            engine = engine_for(ctx, seed)
            start = len(ctx.regions.regions) // 2
            engine.state.apply(make_event(K.FOUNDING, ("a",), region=start, population=500))
            engine.strike(5.0, kind, start, 0.95)
            casualties = last_disaster(engine).payload["casualties"]
            assert isinstance(casualties, dict)
            loss = casualties["a"]
            assert isinstance(loss, float)
            total += loss
        return total / 100

    assert mean_loss("meteor") > 0.6
    assert mean_loss("meteor") > 1.35 * mean_loss("flood")


def test_a_disaster_that_reaches_more_than_64_peoples_is_recorded_in_chunks() -> None:
    peoples = tuple(make_people(f"p{i:03d}") for i in range(300))
    cells = np.full((70, 120), int(Terrain.PLAINS), dtype=np.uint8)
    ctx = make_ctx(cells, target=20, peoples=peoples, params=SimParams(), disasters=True)
    n = len(ctx.regions.regions)
    assert n > 350
    engine = engine_for(ctx)
    foundings = [
        make_event(K.FOUNDING, (p.id,), region=region, population=500)
        for p, region in zip(peoples, range(n), strict=False)
    ]
    for founding in foundings:
        engine.state.apply(founding)
    centre = n // 2
    engine.strike(5.0, "meteor", centre, 1.0)
    disasters = [e for e in engine.events if e.kind == K.DISASTER]
    assert len(disasters) >= 2
    assert all(len(e.actors) <= 64 for e in disasters)
    assert all(e.time == 5.0 and e.region == centre for e in disasters)
    actors = [pid for e in disasters for pid in e.actors]
    assert len(actors) == len(set(actors)) > 64  # every sufferer exactly once
    zone = set(engine._blast_zone(centre, 1 + int(1.0 * 0.30 * n)))  # pyright: ignore[reportPrivateUsage]
    owned_in_zone = {r for r in zone if r < len(peoples)}  # peoples p000.. own regions 0..299
    assert {int(pid[1:]) for pid in actors} == owned_in_zone
    for e in disasters:  # each chunk's casualties and ruined land concern only its own peoples
        assert set(e.payload["casualties"]) <= set(e.actors)  # type: ignore[arg-type]
        for region in e.payload["lost_regions"]:  # type: ignore[union-attr]
            assert f"p{region:03d}" in e.actors
    listed: list[str] = []
    for e in disasters:
        ruins = e.payload["ruins"]
        assert isinstance(ruins, dict)
        listed.extend(ruins)
    assert len(listed) == len(set(listed)) > 64  # each ruin is recorded once, not per chunk
    # and the whole thing replays cleanly
    from sim_helpers import replay

    assert replay(ctx, (*foundings, *engine.events), 0.0).snapshot() == engine.state.snapshot()


def test_a_plague_can_extinguish_a_small_people() -> None:
    ctx = ctx_for("a", min_viable_population=20.0)
    extinct = 0
    for seed in range(120):
        engine = engine_for(ctx, seed)
        engine.state.apply(make_event(K.FOUNDING, ("a",), region=0, population=21))
        engine._plague(1.0)  # pyright: ignore[reportPrivateUsage]
        if [e.kind for e in engine.events] == [K.DISASTER, K.EXTINCTION]:
            extinct += 1
            assert engine.events[1].time == engine.events[0].time
            assert not engine.state.is_alive("a")
    assert extinct > 20


def test_plagues_travel_along_alliances() -> None:
    ctx = ctx_for("ab", width=120, height=3, target=36)
    ends = sorted(ctx.regions.regions, key=lambda r: r.centroid[0])
    far_apart = (ends[0].id, ends[-1].id)  # no contact at all: only the alliance joins them
    infected = 0
    for seed in range(300):
        engine = engine_for(ctx, seed)
        for pid, region in zip("ab", far_apart, strict=True):
            engine.state.apply(make_event(K.FOUNDING, (pid,), region=region, population=500))
        engine.state.apply(make_event(K.ALLIANCE, ("a", "b"), time=0.5))
        engine._plague(1.0)  # pyright: ignore[reportPrivateUsage]
        infected += len(engine.events[0].actors) == 2
    assert 70 < infected < 170  # each plague starts in either; spreads across the alliance 40%


def test_the_sufferers_are_listed_by_name_up_to_three_then_counted() -> None:
    from mapsimulation.sim.engine import _disaster_text  # pyright: ignore[reportPrivateUsage]

    assert _disaster_text("flood", 7, 0.1, []).endswith("{region:7}.")
    assert _disaster_text("flood", 7, 0.1, ["a"]).endswith("; the {people:a} suffer.")
    assert _disaster_text("flood", 7, 0.1, ["a", "b"]).endswith(
        "; the {people:a} and the {people:b} suffer."
    )
    three = _disaster_text("flood", 7, 0.1, ["a", "b", "c"])
    assert three.endswith("the {people:a}, the {people:b} and the {people:c} suffer.")
    assert _disaster_text("flood", 7, 0.1, list("abcd")).endswith("; 4 peoples suffer.")


def test_plagues_favour_big_peoples_spread_to_contacts_and_never_ruin_land() -> None:
    ctx = ctx_for("abc", width=60, height=10, target=40)
    chain = [0]
    while len(chain) < 3:
        chain.append(next(n for n in sorted(ctx.regions.neighbors[chain[-1]]) if n not in chain))
    spread = 0
    for seed in range(300):
        engine = engine_for(ctx, seed)
        for pid, region, pop in zip("abc", chain, (3000, 300, 300), strict=True):
            engine.state.apply(make_event(K.FOUNDING, (pid,), region=region, population=pop))
        engine._plague(1.0)  # pyright: ignore[reportPrivateUsage]
        event = engine.events[0]
        payload = event.payload
        assert payload["type"] == "plague"
        assert payload["regions"] == []
        assert payload["lost_regions"] == []
        assert all(0.0 <= c <= 0.6 for c in payload["casualties"].values())  # type: ignore[union-attr]
        assert set(payload["casualties"]) == set(event.actors)  # type: ignore[arg-type]
        spread += len(event.actors) > 1
        assert event.region in {chain[0], chain[1], chain[2]}
    victims_of_first = sum(1 for seed in range(300) if _first_victim(ctx, chain, seed) == "a")
    assert victims_of_first > 300 * 0.6  # the big people catches it most often
    assert spread > 60


def _first_victim(ctx: SimContext, chain: list[int], seed: int) -> str:
    engine = engine_for(ctx, seed)
    for pid, region, pop in zip("abc", chain, (3000, 300, 300), strict=True):
        engine.state.apply(make_event(K.FOUNDING, (pid,), region=region, population=pop))
    engine._plague(1.0)  # pyright: ignore[reportPrivateUsage]
    owner = engine.state.owner[engine.events[0].region or 0]
    assert owner is not None
    return owner


def test_a_plague_in_an_empty_world_does_nothing() -> None:
    engine = engine_for(ctx_for("a"))
    engine._plague(1.0)  # pyright: ignore[reportPrivateUsage]
    assert not engine.events


# ---- whole histories --------------------------------


def test_disasters_appear_in_histories_and_in_each_affected_peoples_log() -> None:
    peoples = tuple(
        make_people(f"p{i}", sociability=0.6, mercantilism=0.6, honor=0.6) for i in range(6)
    )
    ctx = make_ctx(width=60, height=40, target=60, peoples=peoples, disasters=True, splits=True)
    seen: Counter[str] = Counter()
    for seed in range(5):
        homes = assign_homes(peoples, ctx, random.Random(seed))
        result = simulate(ctx, homes, rng=random.Random(seed), start=0.0, end=1000.0)
        check_history(ctx, result, 0.0, 1000.0)
        for e in result.events:
            if e.kind == K.DISASTER:
                seen[str(e.payload["type"])] += 1
                for pid in e.actors:
                    assert e in people_log(result.events, pid)
    assert sum(seen.values()) > 30
    assert len(seen) >= 4  # several different kinds occur
    assert "meteor" in seen or sum(seen.values()) > 100


def test_disasters_can_be_switched_off_in_a_whole_history() -> None:
    peoples = tuple(make_people(f"p{i}") for i in range(4))
    ctx = make_ctx(
        width=50,
        height=30,
        target=60,
        peoples=peoples,
        params=SimParams(disaster_rate=0.0),
        disasters=True,
    )
    homes = assign_homes(peoples, ctx, random.Random(1))
    result = simulate(ctx, homes, rng=random.Random(1), start=0.0, end=1000.0)
    assert K.DISASTER not in {e.kind for e in result.events}


@pytest.mark.parametrize(
    "bad",
    [
        {"disaster_rate": -1.0},
        {"disaster_rate": 500.0},
        {"cataclysm_chance": 1.5},
        {"cataclysm_chance": -0.1},
    ],
)
def test_disaster_parameters_are_bounded(bad: dict[str, float]) -> None:
    with pytest.raises(ValueError, match=r"should be|Input"):
        SimParams(**cast("dict[str, Any]", bad))


# ---- ruins: a scar that heals ------------------------------------------------------------


def ruin(state: WorldState, region: int = 0, until: float = 70.0) -> None:
    owned = state.owner[region] is not None
    state.apply(
        disaster(
            ("a",) if owned else (),
            time=10.0,
            region=region,
            regions=[region],
            casualties={"a": 0.1} if owned else {},
            lost_regions=[region] if owned else [],
            ruins={str(region): until},
        )
    )


def test_a_ruined_region_cannot_be_settled_until_it_recovers() -> None:
    state = fresh()
    ruin(state, 0, until=70.0)
    assert state.owner[0] is None
    assert state.is_ruined(0, 69.9)
    assert not state.is_ruined(0, 70.0)
    for time in (11.0, 69.9):
        before = state.snapshot()
        with pytest.raises(InvalidEventError, match="lies in ruins until year 70"):
            state.apply(make_event(K.EXPANSION, ("b",), time=time, region=0))
        assert state.snapshot() == before
    state.apply(make_event(K.EXPANSION, ("b",), time=70.0, region=0))
    assert state.owner[0] == "b"


def test_empty_land_can_be_ruined_too() -> None:
    state = fresh()
    ruin(state, 9, until=50.0)
    assert state.is_ruined(9, 20.0)
    with pytest.raises(InvalidEventError, match="lies in ruins"):
        state.apply(make_event(K.EXPANSION, ("a",), time=20.0, region=9))


def test_a_homeland_cannot_be_founded_in_ruins() -> None:
    state = WorldState(ctx_for(), 0.0)
    state.apply(make_event(K.FOUNDING, ("a",), region=0, population=500))
    ruin(state, 0, until=70.0)
    with pytest.raises(InvalidEventError, match="lies in ruins"):
        state.apply(make_event(K.FOUNDING, ("b",), time=20.0, region=0, population=500))


def test_later_ruins_never_shorten_an_earlier_one() -> None:
    state = fresh()
    ruin(state, 9, until=90.0)
    state.apply(disaster((), time=20.0, region=9, regions=[9], ruins={"9": 40.0}))
    assert state.ruined_until[9] == 90.0


def test_ruins_are_part_of_the_snapshot_and_survive_a_copy() -> None:
    state = fresh()
    plain = state.snapshot()
    ruin(state, 9, until=50.0)
    assert state.snapshot() != plain
    clone = state.copy()
    assert clone.snapshot() == state.snapshot()
    clone.ruined_until[9] = 99.0
    assert state.ruined_until[9] == 50.0  # independent


def test_disasters_without_ruins_leave_no_scar_so_old_histories_still_replay() -> None:
    state = fresh()
    state.apply(disaster(casualties={"a": 0.4}, lost_regions=[0]))
    assert state.ruined_until == {}
    state.apply(make_event(K.EXPANSION, ("b",), time=11.0, region=0))


def test_a_strike_records_every_ruin_with_its_recovery_year() -> None:
    engine, start = populated_engine(ruin_years=40.0)
    engine.state.apply(make_event(K.FOUNDING, ("a",), region=start, population=500))
    engine.strike(5.0, "earthquake", start, 0.6)
    ruins = last_disaster(engine).payload["ruins"]
    assert ruins == {str(start): 45.0}
    assert engine.state.ruined_until == {start: 45.0}


def test_a_meteor_ruins_empty_land_as_well_as_settled_land() -> None:
    engine, start = populated_engine()
    engine.strike(5.0, "meteor", start, 0.95)  # nobody lives anywhere
    (event,) = engine.events
    assert event.payload["lost_regions"] == []
    assert event.payload["ruins"]
    assert set(engine.state.ruined_until) == {int(r) for r in event.payload["ruins"]}  # type: ignore[union-attr]


def test_ruined_land_is_not_offered_to_settlers_by_land_or_sea() -> None:
    engine, start = populated_engine(ruin_years=40.0)
    engine.state.apply(make_event(K.FOUNDING, ("a",), region=start, population=500))
    neighbours = sorted(engine.ctx.regions.neighbors[start])
    assert neighbours
    engine.state.ruined_until.update(dict.fromkeys(neighbours, 45.0))
    assert engine._free_neighbors("a", 10.0) == []  # pyright: ignore[reportPrivateUsage]
    assert engine._free_neighbors("a", 45.0) == neighbours  # pyright: ignore[reportPrivateUsage]
    assert engine._settleable(neighbours[0], 45.0)  # pyright: ignore[reportPrivateUsage]
    assert not engine._settleable(neighbours[0], 44.9)  # pyright: ignore[reportPrivateUsage]


def test_disaster_text_mentions_the_ruins() -> None:
    engine, start = populated_engine()
    engine.state.apply(make_event(K.FOUNDING, ("a",), region=start, population=500))
    engine.strike(5.0, "earthquake", start, 0.3)
    assert "ruins" not in last_disaster(engine).text
    engine.strike(6.0, "earthquake", start, 0.6)
    assert "lies in ruins" in last_disaster(engine).text


def test_nobody_settles_ruined_land_in_whole_histories() -> None:
    peoples = tuple(make_people(f"p{i}", ambition=0.9, seafaring=0.9) for i in range(6))
    ctx = make_ctx(
        width=60,
        height=40,
        target=60,
        peoples=peoples,
        params=SimParams(disaster_rate=30.0, ruin_years=80.0),
        disasters=True,
        splits=True,
    )
    ruins_seen = 0
    for seed in range(4):
        homes = assign_homes(peoples, ctx, random.Random(seed))
        result = simulate(ctx, homes, rng=random.Random(seed), start=0.0, end=1000.0)
        check_history(ctx, result, 0.0, 1000.0)
        until: dict[int, float] = {}
        for e in result.events:
            if e.kind == K.EXPANSION:
                assert e.region is not None
                assert until.get(e.region, -1.0) <= e.time
            if e.kind == K.DISASTER:
                ruins = e.payload["ruins"]
                assert isinstance(ruins, dict)
                for key, year in ruins.items():
                    until[int(key)] = float(year)  # type: ignore[arg-type]
                    ruins_seen += 1
    assert ruins_seen > 10


def test_ruin_years_is_a_bounded_positive_number() -> None:
    assert SimParams().ruin_years > 0
    for bad in (0.0, -5.0, 1e9):
        with pytest.raises(ValueError, match=r"should be|Input"):
            SimParams(ruin_years=bad)
