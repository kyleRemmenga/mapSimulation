"""Isolation: a province cut off from its realm's core may secede peacefully."""

import random

import numpy as np

from cartulary.mapgrid import Terrain
from cartulary.model import Event, SimParams
from cartulary.model import EventKind as K
from cartulary.sim.engine import _Engine  # pyright: ignore[reportPrivateUsage]
from cartulary.sim.state import SimContext
from sim_helpers import make_ctx, make_event, make_event_with, make_people

P, M, F = Terrain.PLAINS, Terrain.MOUNTAIN, Terrain.FOREST


def world(effect: float) -> tuple[SimContext, dict[str, int]]:
    """Forest | plains | mountain blocks, one region each, with fast splitting."""
    cells = np.zeros((6, 30), dtype=np.uint8)
    cells[:, :10] = int(F)
    cells[:, 10:20] = int(P)
    cells[:, 20:] = int(M)
    ctx = make_ctx(
        cells,
        target=60,
        peoples=(make_people("a", cohesion=0.0), make_people("b")),
        params=SimParams(split_chance=1.0, isolation_effect=effect, barrier_effect=0.0),
        splits=True,
    )
    return ctx, {ctx.regions.regions[r].dominant_terrain.name: r for r in range(3)}


def realm(effect: float, seed: int, held: list[str]) -> tuple[_Engine, dict[str, int]]:
    ctx, region = world(effect)
    engine = _Engine(ctx, random.Random(seed), 0.0, 1000.0)
    first, *rest = held
    engine.state.apply(make_event(K.FOUNDING, ("a",), region=region[first], population=5000))
    for name in rest:
        engine.state.apply(make_event(K.EXPANSION, ("a",), region=region[name]))
    return engine, region


def test_a_realm_is_cut_by_a_hard_border_or_a_gap_but_not_by_an_easy_one() -> None:
    engine, _ = realm(1.0, 0, ["PLAINS", "MOUNTAIN"])  # a mountain wall between them
    pieces = engine._holding_pieces(sorted(engine.state.regions_of["a"]))  # pyright: ignore[reportPrivateUsage]
    assert len(pieces) == 2
    engine, _ = realm(1.0, 0, ["FOREST", "PLAINS"])  # forest is an easy border
    assert len(engine._holding_pieces(sorted(engine.state.regions_of["a"]))) == 1  # pyright: ignore[reportPrivateUsage]
    engine, _ = realm(1.0, 0, ["FOREST", "MOUNTAIN"])  # not touching at all
    assert len(engine._holding_pieces(sorted(engine.state.regions_of["a"]))) == 2  # pyright: ignore[reportPrivateUsage]


def test_no_random_draw_unless_a_piece_is_cut_off_and_the_effect_is_on() -> None:
    for effect, held in ((1.0, ["FOREST", "PLAINS"]), (0.0, ["PLAINS", "MOUNTAIN"])):
        engine, _ = realm(effect, 0, held)
        before = engine.rng.getstate()
        assert engine._try_isolation("a", 1.0) is False  # pyright: ignore[reportPrivateUsage]
        assert engine.rng.getstate() == before
        assert not [e for e in engine.events if e.kind == K.SPLIT]


def isolation_splits(effect: float, held: list[str], seeds: int = 300) -> list[tuple[int, ...]]:
    out: list[tuple[int, ...]] = []
    for seed in range(seeds):
        engine, _ = realm(effect, seed, held)
        if engine._try_isolation("a", 1.0):  # pyright: ignore[reportPrivateUsage]
            (split,) = [e for e in engine.events if e.kind == K.SPLIT]
            assert split.payload["cause"] == "isolation"
            assert engine.state.person(str(split.actors[1])).origin == "split"
            out.append(tuple(split.payload["regions"]))  # type: ignore[arg-type]
    return out


def test_the_cut_off_piece_secedes_and_the_core_stays() -> None:
    ctx, region = world(1.0)
    capacity = ctx.capacity
    held = ["PLAINS", "MOUNTAIN"]
    core = max(held, key=lambda n: capacity[region[n]])
    away = next(n for n in held if n != core)
    pieces = isolation_splits(1.0, held)
    assert pieces
    assert set(pieces) == {(region[away],)}


def test_the_chance_grows_with_the_setting_and_is_zero_when_off() -> None:
    held = ["PLAINS", "MOUNTAIN"]
    assert isolation_splits(0.0, held) == []
    low = len(isolation_splits(0.3, held))
    high = len(isolation_splits(1.0, held))
    assert 0 < low < high


def test_a_piece_too_small_to_survive_does_not_secede() -> None:
    def splits(population: float) -> int:
        count = 0
        for seed in range(60):
            ctx, region = world(1.0)
            engine = _Engine(ctx, random.Random(seed), 0.0, 1000.0)
            engine.state.apply(
                make_event(K.FOUNDING, ("a",), region=region["PLAINS"], population=population)
            )
            engine.state.apply(make_event(K.EXPANSION, ("a",), region=region["MOUNTAIN"]))
            count += engine._try_isolation("a", 1.0)  # pyright: ignore[reportPrivateUsage]
        return count

    assert splits(1) == 0
    assert splits(5000) > 0  # the same realm, with enough people, does split


def test_a_whole_simulated_history_with_isolation_splits_replays_exactly() -> None:
    from dataclasses import replace

    from cartulary.mapgen import Template, generate_terrain
    from cartulary.regions import build_regions
    from cartulary.sim.engine import simulate
    from cartulary.sim.setup import assign_homes
    from cartulary.sim.state import replay

    regions = build_regions(
        generate_terrain(Template.MOUNTAINOUS, 70, 50, 4),
        seed=4,
        target_cells_per_region=25,
        layout=2,
    )
    peoples = tuple(make_people(f"p{i}", belligerence=0.5, ambition=0.9) for i in range(4))
    params = replace(SimParams(), isolation_effect=1.0, split_chance=0.5)
    ctx = SimContext(regions, {p.id: p for p in peoples}, params)
    homes = assign_homes(peoples, ctx, random.Random(2))
    result = simulate(ctx, homes, rng=random.Random(2), start=0.0, end=1500.0)
    causes = [e.payload["cause"] for e in result.events if e.kind == K.SPLIT]
    assert "isolation" in causes
    assert replay(ctx, result.events, 0.0).owner == result.state.owner


def drift_rate(isolated: bool) -> float:
    ctx, region = world(0.0)
    drifts = 0
    trials = 400
    for seed in range(trials):
        engine = _Engine(ctx, random.Random(seed), 0.0, 1000.0, fate_rng=random.Random(seed))
        engine.state.apply(make_event(K.FOUNDING, ("a",), region=region["PLAINS"], population=500))
        engine.state.apply(make_event(K.FOUNDING, ("b",), region=region["FOREST"], population=500))
        engine._new_culture("a", 0.0, "founding")  # pyright: ignore[reportPrivateUsage]
        inherited = engine.state.culture_of["a"]
        engine._inherit_culture("b", inherited, 0.0, civil_war=False, isolated=isolated)  # pyright: ignore[reportPrivateUsage]
        drifts += engine.state.culture_of["b"] != inherited
    return drifts / trials


def test_a_province_cut_off_drifts_into_its_own_culture_more_often() -> None:
    assert drift_rate(True) > drift_rate(False) + 0.1


def heresy_rate(isolated: bool) -> float:
    ctx, region = world(0.0)
    heresies = 0
    trials = 400
    for seed in range(trials):
        engine = _Engine(ctx, random.Random(seed), 0.0, 1000.0, fate_rng=random.Random(seed))
        engine.state.apply(make_event(K.FOUNDING, ("a",), region=region["PLAINS"], population=500))
        engine.state.apply(make_event(K.FOUNDING, ("b",), region=region["FOREST"], population=500))
        engine._new_faith("a", 0.0, "founding")  # pyright: ignore[reportPrivateUsage]
        inherited = engine.state.faith_of["a"]
        engine._inherit_faith("b", inherited, 0.0, civil_war=False, isolated=isolated)  # pyright: ignore[reportPrivateUsage]
        heresies += engine.state.faith_of.get("b") != inherited
    return heresies / trials


def test_a_province_cut_off_follows_a_heresy_more_often() -> None:
    assert heresy_rate(True) > heresy_rate(False) + 0.1


def test_the_core_is_the_piece_with_the_capital_not_just_the_richest() -> None:
    ctx, region = world(1.0)
    held = ["PLAINS", "MOUNTAIN"]
    richest = max(held, key=lambda n: ctx.capacity[region[n]])
    poorer = next(n for n in held if n != richest)
    seceded: set[tuple[int, ...]] = set()
    for seed in range(300):
        engine, _ = realm(1.0, seed, held)
        engine._new_place("a", region[poorer], 0.5, "capital")  # pyright: ignore[reportPrivateUsage]
        if engine._try_isolation("a", 1.0):  # pyright: ignore[reportPrivateUsage]
            (split,) = [e for e in engine.events if e.kind == K.SPLIT]
            seceded.add(tuple(split.payload["regions"]))  # type: ignore[arg-type]
    assert seceded == {(region[richest],)}, (
        "the richer piece leaves; the capital's piece is the core"
    )


def test_a_conquered_foreign_capital_does_not_make_its_piece_the_core() -> None:
    ctx, region = world(1.0)
    held = ["PLAINS", "MOUNTAIN"]
    richest = max(held, key=lambda n: ctx.capacity[region[n]])
    poorer = next(n for n in held if n != richest)
    seceded: set[tuple[int, ...]] = set()
    for seed in range(300):
        engine, _ = realm(1.0, seed, held)
        engine.state.apply(make_event(K.FOUNDING, ("b",), region=region["FOREST"], population=100))
        engine._new_place("b", region[poorer], 0.5, "capital")  # pyright: ignore[reportPrivateUsage]
        if engine._try_isolation("a", 1.0):  # pyright: ignore[reportPrivateUsage]
            (split,) = [e for e in engine.events if e.kind == K.SPLIT]
            seceded.add(tuple(split.payload["regions"]))  # type: ignore[arg-type]
    assert seceded == {(region[poorer],)}, (
        "b's capital in a's land leaves the richest piece the core"
    )


# ---- regional culture drift (a cut-off piece that stays) --------------------------------


def drifting_realm(effect: float, seed: int) -> tuple[_Engine, dict[str, int]]:
    engine, region = realm(effect, seed, ["PLAINS", "MOUNTAIN"])
    engine.lrng = random.Random(seed)  # (the default lore stream is one fixed seed)
    engine._new_culture("a", 0.5, "founding")  # pyright: ignore[reportPrivateUsage]
    return engine, region


def regional_events(engine: _Engine) -> list[Event]:
    return [e for e in engine.events if e.kind == K.CULTURE and e.region is not None]


def test_a_cut_off_piece_that_stays_may_drift_into_a_regional_culture() -> None:
    drifted = 0
    for seed in range(400):
        engine, region = drifting_realm(1.0, seed)
        before = engine.state.culture_of["a"]
        engine._drift_region("a", [region["MOUNTAIN"]], 0.5, 1.0)  # pyright: ignore[reportPrivateUsage]
        events = regional_events(engine)
        if not events:
            continue
        drifted += 1
        (event,) = events
        assert event.payload["regions"] == [region["MOUNTAIN"]]
        assert event.region == region["MOUNTAIN"]
        assert engine.state.culture_of["a"] == before  # the people keeps its own culture
        rid = engine.state.regional_culture_of(region["MOUNTAIN"])
        assert rid is not None
        assert rid != before
        assert engine.state.cultures[rid].parent == before
        assert engine.state.regional_culture_of(region["PLAINS"]) is None
        for _ in range(50):  # a piece drifts once
            engine._drift_region("a", [region["MOUNTAIN"]], 0.5, 2.0)  # pyright: ignore[reportPrivateUsage]
        assert len(regional_events(engine)) == 1
    assert 0 < drifted < 400


def test_drift_text_lists_the_piece_and_no_drift_without_splitting() -> None:
    from dataclasses import replace

    engine, region = drifting_realm(1.0, 0)
    for t in range(1, 200):
        engine._drift_region("a", [region["MOUNTAIN"]], 1.0, float(t))  # pyright: ignore[reportPrivateUsage]
    (event,) = regional_events(engine)
    assert "taking" not in event.text
    assert f"{{region:{region['MOUNTAIN']}}} grow into" in event.text
    _, region = drifting_realm(1.0, 0)
    off, _ = drifting_realm(1.0, 0)
    off.ctx = replace(off.ctx, params=replace(off.ctx.params, split_chance=0.0))
    for t in range(1, 200):
        off._drift_region("a", [region["MOUNTAIN"]], 1.0, float(t))  # pyright: ignore[reportPrivateUsage]
    assert not regional_events(off)


def test_drift_draws_only_from_the_lore_stream() -> None:
    engine, region = drifting_realm(1.0, 3)
    states = (engine.rng.getstate(), engine.drng.getstate(), engine.frng.getstate())
    for t in range(1, 200):
        engine._drift_region("a", [region["MOUNTAIN"]], 0.5, float(t))  # pyright: ignore[reportPrivateUsage]
    assert (engine.rng.getstate(), engine.drng.getstate(), engine.frng.getstate()) == states


def test_no_drift_when_off_or_nothing_is_cut_off_or_there_is_no_culture() -> None:
    cases = (
        (0.0, ["PLAINS", "MOUNTAIN"], True),  # effect off
        (1.0, ["FOREST", "PLAINS"], True),  # nothing cut off
        (1.0, ["PLAINS", "MOUNTAIN"], False),  # no culture to drift from
    )
    for effect, held, has_culture in cases:
        for seed in range(40):
            engine, _ = realm(effect, seed, held)
            engine.lrng = random.Random(seed)
            if has_culture:
                engine._new_culture("a", 0.5, "founding")  # pyright: ignore[reportPrivateUsage]
            lore_state = engine.lrng.getstate()
            engine._try_isolation("a", 1.0)  # pyright: ignore[reportPrivateUsage]
            assert not regional_events(engine)
            if not [e for e in engine.events if e.kind == K.SPLIT]:  # (a split names its child)
                assert engine.lrng.getstate() == lore_state


def test_drift_never_changes_what_isolation_decides() -> None:
    outcomes: list[list[tuple[bool, float]]] = []
    for with_culture in (True, False):
        row: list[tuple[bool, float]] = []
        for seed in range(60):
            engine, _ = realm(1.0, seed, ["PLAINS", "MOUNTAIN"])
            engine.lrng = random.Random(seed)
            if with_culture:
                engine._new_culture("a", 0.5, "founding")  # pyright: ignore[reportPrivateUsage]
            seceded = engine._try_isolation("a", 1.0)  # pyright: ignore[reportPrivateUsage]
            row.append((seceded, engine.rng.random()))
        outcomes.append(row)
    assert outcomes[0] == outcomes[1]


def test_a_simulated_history_with_regional_drift_replays_exactly() -> None:
    from dataclasses import replace

    from cartulary.lore import culture_history
    from cartulary.mapgen import Template, generate_terrain
    from cartulary.regions import build_regions
    from cartulary.sim.engine import simulate
    from cartulary.sim.setup import assign_homes
    from cartulary.sim.state import replay

    regions = build_regions(
        generate_terrain(Template.MOUNTAINOUS, 70, 50, 4),
        seed=4,
        target_cells_per_region=25,
        layout=2,
    )
    peoples = tuple(make_people(f"p{i}", belligerence=0.5, ambition=0.9) for i in range(4))
    params = replace(SimParams(), isolation_effect=1.0, split_chance=0.5)
    ctx = SimContext(regions, {p.id: p for p in peoples}, params)
    homes = assign_homes(peoples, ctx, random.Random(2))
    result = simulate(ctx, homes, rng=random.Random(2), start=0.0, end=1500.0)
    drifts = [e for e in result.events if e.kind == K.CULTURE and e.region is not None]
    assert drifts
    assert replay(ctx, result.events, 0.0).snapshot() == result.state.snapshot()
    for e in drifts:  # (a province's drift never enters its people's own culture line)
        culture = e.payload["culture"]
        assert isinstance(culture, dict)
        line = culture_history(result.events, e.actors[0])
        assert all(step["id"] != culture["id"] for step in line)


def test_a_province_that_secedes_takes_its_regional_culture() -> None:
    for seed in range(400):
        engine, region = drifting_realm(1.0, seed)
        engine._drift_region("a", [region["MOUNTAIN"]], 1.0, 1.0)  # pyright: ignore[reportPrivateUsage]
        if not regional_events(engine):
            continue
        rid = engine.state.regional_culture_of(region["MOUNTAIN"])
        assert rid is not None
        assert engine._inheritance("a", [region["MOUNTAIN"]]) == rid  # pyright: ignore[reportPrivateUsage]
        # a piece mostly outside the regional culture inherits the people's own
        both = [region["MOUNTAIN"], region["PLAINS"]]
        assert engine._inheritance("a", both) == engine.state.culture_of["a"]  # pyright: ignore[reportPrivateUsage]
        assert engine._inheritance("a", [region["PLAINS"]]) == engine.state.culture_of["a"]  # pyright: ignore[reportPrivateUsage]
        return
    raise AssertionError("no seed drifted")


def drifted_realm(held: list[str] | None = None) -> tuple[_Engine, dict[str, int], str]:
    for seed in range(400):
        engine, region = realm(1.0, seed, held or ["PLAINS", "MOUNTAIN"])
        engine.lrng = random.Random(seed)
        engine._new_culture("a", 0.5, "founding")  # pyright: ignore[reportPrivateUsage]
        engine._drift_region("a", [region["MOUNTAIN"]], 1.0, 1.0)  # pyright: ignore[reportPrivateUsage]
        rid = engine.state.regional_culture_of(region["MOUNTAIN"])
        if rid is not None:
            return engine, region, rid
    raise AssertionError("no seed drifted")


def child_payload(pid: str) -> dict[str, object]:
    return {"id": pid, "name": pid.title(), "origin": "split"}


def culture_after_birth(engine: _Engine, child: str, rid: str) -> str:
    """The culture a born people took, whether it joined the regional one or drifted from it."""
    culture = engine.state.culture_of[child]
    assert culture == rid or engine.state.cultures[culture].parent == rid
    return culture


def test_a_forced_split_and_a_forced_collapse_inherit_the_regional_culture() -> None:
    engine, region, rid = drifted_realm()
    mountain = region["MOUNTAIN"]
    engine._apply_forced(  # pyright: ignore[reportPrivateUsage]
        make_event_with(
            K.SPLIT,
            ("a", "c"),
            2.0,
            {
                "child": child_payload("c"),
                "cause": "isolation",
                "regions": [mountain],
                "population_share": 0.3,
            },
        )
    )
    culture_after_birth(engine, "c", rid)

    engine, region, rid = drifted_realm(["PLAINS", "MOUNTAIN", "FOREST"])
    engine._apply_forced(  # pyright: ignore[reportPrivateUsage]
        make_event_with(
            K.COLLAPSE,
            ("a", "d", "e"),
            2.0,
            {
                "children": [
                    {
                        "child": child_payload("d"),
                        "regions": [region["MOUNTAIN"]],
                        "population_share": 0.3,
                    },
                    {
                        "child": child_payload("e"),
                        "regions": [region["FOREST"]],
                        "population_share": 0.2,
                    },
                ]
            },
        )
    )
    culture_after_birth(engine, "d", rid)
    # (the forest successor drifted nowhere: it takes the people's own culture)
    assert engine.state.culture_of["e"] != rid


def test_a_natural_isolation_split_inherits_the_regional_culture() -> None:
    for seed in range(400):
        engine, region = drifting_realm(1.0, seed)
        engine._drift_region("a", [region["MOUNTAIN"]], 1.0, 1.0)  # pyright: ignore[reportPrivateUsage]
        rid = engine.state.regional_culture_of(region["MOUNTAIN"])
        if rid is None:
            continue
        if engine._split(  # pyright: ignore[reportPrivateUsage]
            "a",
            engine.state.person("a"),
            sorted(engine.state.regions_of["a"]),
            2.0,
            civil_war=False,
            cut_off=[region["MOUNTAIN"]],
        ):
            (child,) = [p for p in engine.state.living() if p not in ("a", "b")]
            culture_after_birth(engine, child, rid)
            return
    raise AssertionError("no seed split")
