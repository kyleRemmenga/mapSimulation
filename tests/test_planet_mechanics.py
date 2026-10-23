"""The simulation's mechanics on a planet: the same rules, on a sphere's graph and distances."""

import os
import random
import subprocess
import sys
from collections import deque

import numpy as np
import pytest
from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st

from cartulary.mapgen import Template
from cartulary.mapgrid import Terrain
from cartulary.model import EventKind, SimParams
from cartulary.planet import (
    PlanetMap,
    build_planet_regions,
    generate_planet_terrain,
    make_sphere,
)
from cartulary.sim.engine import SimResult, _Engine, blast_zone, simulate  # pyright: ignore[reportPrivateUsage]
from cartulary.sim.setup import assign_homes
from cartulary.sim.state import SimContext, WorldState
from sim_helpers import make_event, make_people
from test_sim_engine import check_history

K = EventKind


def world(
    template: Template = Template.CONTINENT, frequency: int = 14, seed: int = 2, target: int = 20
) -> PlanetMap:
    sphere = make_sphere(frequency)
    cells = generate_planet_terrain(template, sphere, seed)
    return build_planet_regions(sphere, cells, seed=seed, target_cells_per_region=target)


def peoples(count: int, **traits: float):
    return tuple(
        make_people(f"p{i}", belligerence=0.7, martial=0.5, **traits) for i in range(count)
    )


def history(
    pm: PlanetMap, count: int = 5, seed: int = 1, end: float = 800.0, **params: float
) -> tuple[SimContext, SimResult]:
    folk = peoples(count)
    ctx = SimContext(pm, {p.id: p for p in folk}, SimParams(**params))  # type: ignore[arg-type]
    homes = assign_homes(folk, ctx, random.Random(seed))
    return ctx, simulate(ctx, homes, rng=random.Random(seed), start=0.0, end=end)


def connected(pm: PlanetMap, regions: set[int]) -> bool:
    start = next(iter(regions))
    seen, queue = {start}, deque([start])
    while queue:
        for n in pm.neighbors[queue.popleft()] & regions:
            if n not in seen:
                seen.add(n)
                queue.append(n)
    return seen == regions


# ---- geometry the rules lean on ---------------------------------------------------------------


def test_coastal_regions_are_exactly_those_touching_water() -> None:
    pm = world()
    sphere = pm.sphere
    for region in pm.regions:
        wet = any(
            pm.labels[n] < 0
            for cell in np.flatnonzero(pm.labels == region.id).tolist()
            for n in sphere.neighbors[cell]
        )
        assert region.coastal == wet


def test_mountain_borders_are_harder_to_cross_than_plains_borders() -> None:
    pm = world(Template.MOUNTAINOUS, frequency=18)
    high = [
        b for (a, _), b in pm.barriers.items() if pm.regions[a].dominant_terrain == Terrain.MOUNTAIN
    ]
    low = [
        b for (a, _), b in pm.barriers.items() if pm.regions[a].dominant_terrain == Terrain.PLAINS
    ]
    assert high
    assert low
    assert np.mean(high) > np.mean(low)


def test_changing_the_terrain_changes_the_layout_fingerprint() -> None:
    pm = world()
    cells = pm.cells.copy()
    land = int(np.flatnonzero(cells != Terrain.WATER)[0])
    cells[land] = Terrain.WATER
    other = build_planet_regions(pm.sphere, cells, seed=2, target_cells_per_region=20)
    assert other.fingerprint() != pm.fingerprint()
    taller = build_planet_regions(
        make_sphere(15),
        generate_planet_terrain(Template.CONTINENT, make_sphere(15), 2),
        seed=2,
        target_cells_per_region=20,
    )
    assert taller.fingerprint() != pm.fingerprint()


def test_the_terrain_aims_for_the_templates_land_share() -> None:
    from cartulary.mapgen import _PROFILES  # pyright: ignore[reportPrivateUsage]

    sphere = make_sphere(24)
    for template in (Template.CONTINENT, Template.ISLANDS, Template.ARCHIPELAGO):
        cells = generate_planet_terrain(template, sphere, 3)
        land = float((cells != Terrain.WATER).mean())
        assert abs(land - _PROFILES[template].land) < 0.12, template


def test_a_fine_noise_octave_never_leaves_the_unit_range() -> None:
    from cartulary.planet.terrain import fbm3

    rng = np.random.default_rng(5)
    pts = rng.normal(size=(2000, 3))
    for octaves in (1, 3, 6):
        out = fbm3(pts, 9, 1.7, octaves)
        assert out.min() >= 0.0
        assert out.max() <= 1.0


# ---- the engine reads distances and neighbours ------------------------------------------------


@settings(max_examples=15, deadline=None)
@given(size=st.integers(1, 30), pick=st.integers(0, 10_000))
def test_a_blast_zone_is_connected_nested_and_starts_at_the_epicentre(size: int, pick: int) -> None:
    pm = world()
    epicentre = pick % len(pm.regions)
    zone = blast_zone(pm, epicentre, size)
    assert epicentre in zone
    assert zone == sorted(set(zone))
    assert len(zone) <= max(size, 1) + max(
        len(n) for n in pm.neighbors
    )  # (a ring may overshoot a little)
    assert connected(pm, set(zone))
    assert set(blast_zone(pm, epicentre, max(1, size // 2))) <= set(zone)


def test_a_blast_zone_takes_the_nearest_regions_first() -> None:
    pm = world()
    here = pm.regions[0].centroid
    zone = blast_zone(pm, 0, 6)
    inside = max(np.dot(pm.regions[r].centroid, here) for r in zone if r != 0)
    outside = [r for r in range(len(pm.regions)) if r not in zone and r in pm.neighbors[0]]
    # (a neighbour left out is no nearer than the farthest region in the zone's last ring)
    for r in outside:
        assert np.dot(pm.regions[r].centroid, here) <= max(inside, 1.0)


def test_homelands_are_spread_apart_on_the_sphere() -> None:
    pm = world(frequency=18)
    folk = peoples(4)
    ctx = SimContext(pm, {p.id: p for p in folk}, SimParams())
    homes = assign_homes(folk, ctx, random.Random(3))
    assert len(set(homes.values())) == 4
    spots = np.array([pm.regions[r].centroid for r in homes.values()])
    chords = [float(np.linalg.norm(spots[i] - spots[j])) for i in range(4) for j in range(i)]  # pyright: ignore[reportUnknownArgumentType]
    anywhere = np.array([r.centroid for r in pm.regions])
    typical = np.mean(np.linalg.norm(anywhere[:, None] - anywhere[None], axis=2))
    assert min(chords) > 0.25 * typical  # (peoples are not packed into one corner)


def _engine_with_realm(pm: PlanetMap, regions: list[int]) -> _Engine:
    ctx = SimContext(pm, {"a": make_people("a")}, SimParams(split_chance=0.0))
    engine = _Engine(ctx, random.Random(4), 0.0, 100.0)
    engine.state.apply(make_event(K.FOUNDING, ("a",), region=regions[0], population=500))
    for r in regions[1:]:
        engine.state.apply(make_event(K.EXPANSION, ("a",), time=1.0, region=r))
    return engine


def _a_big_piece(pm: PlanetMap, size: int) -> list[int]:
    landmass = max({r.landmass for r in pm.regions}, key=lambda m: len(pm.regions_on_landmass(m)))
    start = pm.regions_on_landmass(landmass)[0].id
    piece, queue = [start], deque([start])
    while queue and len(piece) < size:
        for n in sorted(pm.neighbors[queue.popleft()]):
            if n not in piece and len(piece) < size:
                piece.append(n)
                queue.append(n)
    return piece


def test_a_breakaway_province_is_one_connected_piece_of_the_realm() -> None:
    pm = world(frequency=18)
    realm = _a_big_piece(pm, 14)
    engine = _engine_with_realm(pm, realm)
    owned = sorted(engine.state.regions_of["a"])
    taken = engine._breakaway(owned, 4)  # pyright: ignore[reportPrivateUsage]
    assert 1 <= len(taken) <= 4
    assert set(taken) <= set(owned)
    assert connected(pm, set(taken))


def test_a_partition_covers_the_realm_without_overlap() -> None:
    pm = world(frequency=18)
    engine = _engine_with_realm(pm, _a_big_piece(pm, 16))
    owned = sorted(engine.state.regions_of["a"])
    groups = engine._partition(owned, 3)  # pyright: ignore[reportPrivateUsage]
    assert groups is not None
    flat = [r for g in groups for r in g]
    assert len(flat) == len(set(flat))
    assert set(flat) <= set(owned)
    assert all(connected(pm, set(g)) for g in groups if g)


# ---- whole histories --------------------------------------------------------------------------


@pytest.mark.parametrize("template", [Template.CONTINENT, Template.ISLANDS, Template.MOUNTAINOUS])
def test_each_kind_of_planet_runs_a_clean_history(template: Template) -> None:
    pm = world(template, frequency=16, seed=6)
    ctx, result = history(pm, count=6, seed=6)
    check_history(ctx, result, 0.0, 800.0)
    kinds = {e.kind for e in result.events}
    assert {K.FOUNDING, K.EXPANSION} <= kinds


def test_islands_are_settled_across_the_sea() -> None:
    pm = world(Template.ISLANDS, frequency=18, seed=3, target=12)
    ctx, result = history(pm, count=6, seed=3, end=1500.0, sea_range=6.0, sea_bridge=14.0)
    check_history(ctx, result, 0.0, 1500.0)
    by_sea = [e for e in result.events if e.kind == K.EXPANSION and e.payload.get("by_sea")]
    assert by_sea
    for e in by_sea:
        origin = e.payload["from_region"]
        assert isinstance(origin, int)
        assert e.region is not None
        assert pm.regions[origin].landmass != pm.regions[e.region].landmass


def test_vassals_wars_disasters_and_splits_all_happen_and_stay_consistent() -> None:
    pm = world(frequency=16, seed=8)
    ctx, result = history(
        pm,
        count=7,
        seed=8,
        end=1500.0,
        vassal_chance=0.8,
        war_chance=0.5,
        disaster_rate=20.0,
        split_chance=0.3,
    )
    check_history(ctx, result, 0.0, 1500.0)
    seen = {e.kind for e in result.events}
    assert {K.WAR_DECLARED, K.WAR_ENDED, K.DISASTER} <= seen
    assert K.VASSAL in seen or K.SPLIT in seen or K.COLLAPSE in seen


def test_a_meteor_on_a_planet_ruins_regions_around_its_epicentre() -> None:
    pm = world(frequency=16, seed=5)
    folk = peoples(3)
    ctx = SimContext(pm, {p.id: p for p in folk}, SimParams(disaster_rate=0.0))
    engine = _Engine(ctx, random.Random(2), 0.0, 100.0)
    homes = assign_homes(folk, ctx, random.Random(2))
    for pid, region in homes.items():
        engine.state.apply(make_event(K.FOUNDING, (pid,), region=region, population=500))
    engine.strike(10.0, "meteor", next(iter(homes.values())), 1.0)
    ruined = [e for e in engine.events if e.kind == K.DISASTER]
    assert ruined
    assert ruined[0].payload["ruins"]


def test_the_same_planet_history_does_not_depend_on_hash_randomisation() -> None:
    code = (
        "import sys, hashlib; sys.path.insert(0, 'tests');"
        "from test_planet_mechanics import world, history;"
        "ctx, r = history(world(frequency=12, seed=4), count=4, seed=4, end=500.0);"
        "from cartulary.model import Event;"
        "from pydantic import TypeAdapter;"
        "ta = TypeAdapter(Event);"
        "print(hashlib.sha256(b''.join(ta.dump_json(e) for e in r.events)).hexdigest())"
    )
    digests: set[str] = set()
    for hashseed in ("0", "7", "4242"):
        env = {**os.environ, "PYTHONHASHSEED": hashseed}
        out = subprocess.run(  # noqa: S603
            [sys.executable, "-c", code], capture_output=True, text=True, env=env, check=True
        )
        digests.add(out.stdout.strip())
    assert len(digests) == 1


@settings(max_examples=5, deadline=None, suppress_health_check=[HealthCheck.too_slow])
@given(seed=st.integers(0, 5000), frequency=st.integers(8, 16))
def test_a_replay_of_a_planet_history_is_the_live_state(seed: int, frequency: int) -> None:
    pm = world(frequency=frequency, seed=seed, target=15)
    ctx, result = history(pm, count=4, seed=seed, end=400.0)
    fresh = WorldState(ctx, 0.0)
    for event in result.events:
        fresh.apply(event)
    assert fresh.snapshot() == result.state.snapshot()
