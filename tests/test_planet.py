"""Planet mode: a sphere of near-equal cells, its terrain and regions, and the simulation on it."""

import random
from collections import deque

import numpy as np
import pytest
from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st
from numpy.typing import NDArray

from cartulary.mapgen import Template
from cartulary.mapgrid import Terrain
from cartulary.model import SimParams
from cartulary.planet import (
    PlanetMap,
    Sphere,
    build_planet_regions,
    generate_planet_terrain,
    make_sphere,
)
from cartulary.planet.render import cell_raster, flat_pixels, globe_pixels, terrain_colors
from cartulary.planet.terrain import value_noise3
from cartulary.sim.engine import simulate
from cartulary.sim.setup import assign_homes
from cartulary.sim.state import SimContext
from sim_helpers import make_people
from test_sim_engine import check_history


def planet(
    template: Template = Template.CONTINENT, frequency: int = 12, seed: int = 3, target: int = 20
) -> tuple[Sphere, NDArray[np.uint8], PlanetMap]:
    sphere = make_sphere(frequency)
    cells = generate_planet_terrain(template, sphere, seed)
    return (
        sphere,
        cells,
        build_planet_regions(sphere, cells, seed=seed, target_cells_per_region=target),
    )


# ---- the sphere -------------------------------------------------------------------------------


@pytest.mark.parametrize("frequency", [2, 3, 8, 16])
def test_a_sphere_has_the_right_cells_and_neighbours(frequency: int) -> None:
    s = make_sphere(frequency)
    assert s.count == 10 * frequency**2 + 2
    assert np.allclose(np.linalg.norm(s.points, axis=1), 1.0)
    degrees = np.array([len(n) for n in s.neighbors])
    assert (degrees == 5).sum() == 12  # the icosahedron's corners
    assert (degrees == 6).sum() == s.count - 12
    for cell, around in enumerate(s.neighbors):
        assert list(around) == sorted(set(around))
        assert all(cell in s.neighbors[n] for n in around)  # symmetric


def test_cells_are_close_to_equal_area_and_one_cell_sits_on_each_pole() -> None:
    s = make_sphere(24)
    assert s.weight.min() > 0.85
    assert s.weight.max() < 1.25
    assert s.weight.mean() == pytest.approx(1.0)
    assert s.latitude.max() == pytest.approx(90.0)
    assert s.latitude.min() == pytest.approx(-90.0)
    assert (np.abs(s.latitude) > 89.999).sum() == 2
    assert s.longitude.min() >= -180.0
    assert s.longitude.max() <= 180.0


def test_a_sphere_is_deterministic_and_checks_its_frequency() -> None:
    a, b = make_sphere(6), make_sphere(6)
    assert np.array_equal(a.points, b.points)
    assert a.neighbors == b.neighbors
    for bad in (1, 129):
        with pytest.raises(ValueError, match="frequency"):
            make_sphere(bad)


# ---- terrain ----------------------------------------------------------------------------------


def test_noise_is_smooth_in_range_and_repeatable() -> None:
    rng = np.random.default_rng(1)
    pts = rng.normal(size=(500, 3)) * 3
    noise = value_noise3(pts, 7)
    assert noise.min() >= 0.0
    assert noise.max() < 1.0
    assert np.array_equal(noise, value_noise3(pts, 7))
    assert not np.array_equal(noise, value_noise3(pts, 8))
    near = value_noise3(pts + 1e-4, 7)
    assert np.abs(near - noise).max() < 0.01  # a tiny step changes it a tiny bit


@pytest.mark.parametrize("template", list(Template))
def test_every_template_makes_land_and_sea_with_every_terrain_valid(template: Template) -> None:
    sphere = make_sphere(16)
    cells = generate_planet_terrain(template, sphere, 4)
    assert cells.shape == (sphere.count,)
    assert set(np.unique(cells).tolist()) <= {int(t) for t in Terrain}
    land = (cells != Terrain.WATER).mean()
    assert 0.1 < land < 0.97  # land-heavy templates leave only a little sea
    assert np.array_equal(cells, generate_planet_terrain(template, sphere, 4))
    assert not np.array_equal(cells, generate_planet_terrain(template, sphere, 5))


def test_the_poles_are_cold() -> None:
    sphere = make_sphere(24)
    cells = generate_planet_terrain(Template.CONTINENT, sphere, 2)
    polar = np.abs(sphere.latitude) > 70
    snow = cells == Terrain.SNOW
    assert snow[polar].mean() > snow[~polar].mean()


# ---- regions ----------------------------------------------------------------------------------


def test_every_land_cell_belongs_to_one_connected_region_and_water_to_none() -> None:
    sphere, cells, pm = planet()
    assert ((pm.labels >= 0) == (cells != Terrain.WATER)).all()
    for region in pm.regions:
        members = set(np.flatnonzero(pm.labels == region.id).tolist())
        assert len(members) == region.cell_count
        start = next(iter(members))
        seen, queue = {start}, deque([start])
        while queue:
            for n in sphere.neighbors[queue.popleft()]:
                if n in members and n not in seen:
                    seen.add(n)
                    queue.append(n)
        assert seen == members  # contiguous over the sphere's edges


def test_regions_have_symmetric_neighbours_unit_centroids_and_sane_barriers() -> None:
    _, _, pm = planet(Template.MOUNTAINOUS)
    for i, around in enumerate(pm.neighbors):
        assert i not in around
        assert all(i in pm.neighbors[j] for j in around)
    for region in pm.regions:
        assert np.linalg.norm(region.centroid) == pytest.approx(1.0)
        assert len(region.centroid) == 3
        assert sum(region.terrain_counts) == region.cell_count
    for (a, b), hardness in pm.barriers.items():
        assert a < b
        assert b in pm.neighbors[a]
        assert 0.0 <= hardness <= 1.0
    assert pm.barrier(0, 0) == 0.0


def test_regions_follow_the_target_size_and_the_layout_is_stable() -> None:
    sphere, cells, pm = planet(target=25)
    land = int((cells != Terrain.WATER).sum())
    assert land / len(pm.regions) < 25 * 3
    again = build_planet_regions(sphere, cells, seed=3, target_cells_per_region=25)
    assert again.fingerprint() == pm.fingerprint()
    other = build_planet_regions(sphere, cells, seed=4, target_cells_per_region=25)
    assert other.fingerprint() != pm.fingerprint()
    with pytest.raises(ValueError, match="at least 1"):
        build_planet_regions(sphere, cells, seed=1, target_cells_per_region=0)


def test_a_planet_with_no_land_has_no_regions() -> None:
    sphere = make_sphere(4)
    pm = build_planet_regions(sphere, np.zeros(sphere.count, dtype=np.uint8), seed=1)
    assert pm.regions == ()
    assert pm.sea_gaps(10.0) == {}


def test_sea_gaps_join_only_regions_on_different_landmasses() -> None:
    _, _, pm = planet(Template.ISLANDS, frequency=16)
    gaps = pm.sea_gaps(8.0)
    assert gaps
    landmass = {r.id: r.landmass for r in pm.regions}
    for (a, b), distance in gaps.items():
        assert a < b
        assert landmass[a] != landmass[b]
        assert 2 <= distance <= 8
    assert pm.sea_gaps(1.0) == {}  # (boats need at least a strait)
    bridged = pm.sea_gaps(4.0, 30.0)
    assert set(pm.sea_gaps(4.0)) <= set(bridged)  # a bridge only adds crossings


# ---- the two views ----------------------------------------------------------------------------


def test_the_globe_and_the_flat_map_read_the_same_raster() -> None:
    sphere, cells, _ = planet(frequency=8)
    raster = cell_raster(sphere, 72, 36)
    assert raster.shape == (36, 72)
    assert raster.min() >= 0
    assert raster.max() < sphere.count
    colors = terrain_colors(cells)
    flat = flat_pixels(raster, colors)
    assert flat.shape == (36, 72, 3)
    globe = globe_pixels(raster, colors, lon0=0.0, lat0=0.0, size=41)
    assert tuple(globe[20, 20]) == tuple(flat[18, 36])  # the middle looks at (lon 0, lat 0)
    assert tuple(globe[0, 0]) == (14, 18, 28)  # outside the disc


def test_the_globe_is_not_mirrored_or_upside_down() -> None:
    # a raster whose "cell" is its own column or row number reveals which way the globe reads it
    cols = np.tile(np.arange(72, dtype=np.int32), (36, 1))
    rows = np.tile(np.arange(36, dtype=np.int32)[:, None], (1, 72))
    for lat0 in (0.0, 60.0):
        east = globe_pixels(
            cols, np.arange(72, dtype=np.uint8)[:, None].repeat(3, 1), lon0=0.0, lat0=lat0, size=81
        )
        assert east[40, 60, 0] > east[40, 40, 0] > east[40, 20, 0]  # to the right is further east
        north = globe_pixels(
            rows, np.arange(36, dtype=np.uint8)[:, None].repeat(3, 1), lon0=0.0, lat0=lat0, size=81
        )
        assert north[20, 40, 0] < north[40, 40, 0] < north[60, 40, 0]  # up the screen is north
    # looking at the far side reads the opposite half of the flat map
    far = globe_pixels(
        cols, np.arange(72, dtype=np.uint8)[:, None].repeat(3, 1), lon0=180.0, lat0=0.0, size=41
    )
    assert int(far[20, 20, 0]) in (0, 1, 70, 71)


def test_a_planet_map_keeps_its_own_copies_and_the_callers_arrays_stay_writable() -> None:
    sphere = make_sphere(6)
    cells = generate_planet_terrain(Template.CONTINENT, sphere, 1)
    pm = build_planet_regions(sphere, cells, seed=1, target_cells_per_region=10)
    cells[0] = Terrain.PLAINS  # the caller can still paint its own array
    assert not pm.cells.flags.writeable
    assert not pm.labels.flags.writeable


# ---- the simulation on a planet ---------------------------------------------------------------


def run_planet(seed: int, count: int = 5, end: float = 800.0):
    pm = planet(frequency=14, seed=seed, target=25)[2]
    peoples = tuple(
        make_people(f"p{i}", belligerence=0.4 + 0.1 * i, martial=0.3 + 0.1 * i)
        for i in range(count)
    )
    params = SimParams(sea_range=5.0, sea_bridge=10.0, vassal_chance=0.35)
    ctx = SimContext(pm, {p.id: p for p in peoples}, params)
    homes = assign_homes(peoples, ctx, random.Random(seed))
    result = simulate(ctx, homes, rng=random.Random(seed), start=0.0, end=end)
    return ctx, result


@settings(max_examples=6, deadline=None, suppress_health_check=[HealthCheck.too_slow])
@given(seed=st.integers(0, 10_000))
def test_the_engine_runs_on_a_planet_and_keeps_every_invariant(seed: int) -> None:
    ctx, result = run_planet(seed)
    check_history(ctx, result, 0.0, 800.0)
    assert len(result.events) > 20


def test_a_planet_history_is_repeatable_and_settles_land() -> None:
    _, first = run_planet(11)
    _, second = run_planet(11)
    assert first.events == second.events
    assert len({e.region for e in first.events if e.kind.value == "expansion"}) > 5


@settings(max_examples=12, deadline=None)
@given(frequency=st.integers(2, 40))
def test_any_frequency_tiles_cleanly(frequency: int) -> None:
    s = make_sphere(frequency)
    assert s.count == 10 * frequency**2 + 2
    assert {len(n) for n in s.neighbors} == {5, 6}
    assert s.weight.sum() == pytest.approx(s.count)


@settings(max_examples=20, deadline=None)
@given(seed=st.integers(0, 2**32))
def test_squared_chord_orders_points_like_the_great_circle_distance(seed: int) -> None:
    from cartulary.regions import centroid_distance_sq

    rng = np.random.default_rng(seed)
    pts = rng.normal(size=(30, 3))
    pts /= np.linalg.norm(pts, axis=1)[:, None]
    here = tuple(float(v) for v in pts[0])
    chords = [centroid_distance_sq(tuple(float(v) for v in p), here) for p in pts[1:]]
    angles = np.arccos(np.clip(pts[1:] @ pts[0], -1.0, 1.0))
    assert np.argsort(chords).tolist() == np.argsort(angles).tolist()


def test_a_strait_one_water_cell_wide_is_a_two_cell_crossing() -> None:
    sphere = make_sphere(8)
    middle = next(c for c, around in enumerate(sphere.neighbors) if len(around) == 6)
    a = sphere.neighbors[middle][0]
    b = next(n for n in sphere.neighbors[middle] if n != a and n not in sphere.neighbors[a])
    cells = np.zeros(sphere.count, dtype=np.uint8)  # all water
    cells[[a, b]] = Terrain.PLAINS
    pm = build_planet_regions(sphere, cells, seed=1, target_cells_per_region=1)
    assert len(pm.regions) == 2
    assert pm.sea_gaps(6.0) == {(0, 1): 2}
    far = np.zeros(sphere.count, dtype=np.uint8)
    far[[0, sphere.count - 1]] = Terrain.PLAINS  # opposite poles: a long way round
    apart = build_planet_regions(sphere, far, seed=1, target_cells_per_region=1)
    assert apart.sea_gaps(3.0) == {}
    assert apart.sea_gaps(3.0, 40.0) == {
        (0, 1): apart.sea_gaps(60.0)[(0, 1)]
    }  # a bridge joins them


def test_big_landmasses_sample_their_seed_candidates_and_stay_deterministic(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr("cartulary.planet.regions._MIN_SEED_CANDIDATES", 30)
    sphere = make_sphere(14)
    cells = generate_planet_terrain(Template.CONTINENT, sphere, 2)
    first = build_planet_regions(sphere, cells, seed=2, target_cells_per_region=40)
    again = build_planet_regions(sphere, cells, seed=2, target_cells_per_region=40)
    assert first.fingerprint() == again.fingerprint()
    assert len(first.regions) > 5


def test_too_many_regions_are_refused(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("cartulary.planet.regions.MAX_REGIONS", 3)
    sphere = make_sphere(8)
    cells = generate_planet_terrain(Template.CONTINENT, sphere, 2)
    with pytest.raises(ValueError, match="more than 3 regions"):
        build_planet_regions(sphere, cells, seed=2, target_cells_per_region=2)
