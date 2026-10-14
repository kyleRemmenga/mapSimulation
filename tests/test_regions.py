from unittest.mock import patch

import numpy as np
import pytest
from hypothesis import given, settings
from hypothesis import strategies as st
from numpy.typing import NDArray

import mapsimulation.regions as regions_module
from mapsimulation.mapgrid import Terrain, TerrainGrid
from mapsimulation.regions import MAX_REGIONS, RegionMap, build_regions, grow_regions

W, P, F, M = Terrain.WATER, Terrain.PLAINS, Terrain.FOREST, Terrain.MOUNTAIN


def grid_of(rows: list[list[Terrain]]) -> TerrainGrid:
    return TerrainGrid(np.array([[int(t) for t in row] for row in rows], dtype=np.uint8))


def block(
    width: int, height: int, terrain: Terrain = P, *, water_border: bool = False
) -> TerrainGrid:
    cells = np.full((height, width), int(terrain), dtype=np.uint8)
    if water_border:
        cells[0, :] = cells[-1, :] = cells[:, 0] = cells[:, -1] = int(W)
    return TerrainGrid(cells)


def is_connected(labels: NDArray[np.int32], region_id: int) -> bool:
    ys, xs = np.nonzero(labels == region_id)
    members = set(zip(xs.tolist(), ys.tolist(), strict=True))
    start = next(iter(members))
    seen = {start}
    stack = [start]
    while stack:
        x, y = stack.pop()
        for n in ((x + 1, y), (x - 1, y), (x, y + 1), (x, y - 1)):
            if n in members and n not in seen:
                seen.add(n)
                stack.append(n)
    return seen == members


def brute_force_adjacency(labels: NDArray[np.int32]) -> set[tuple[int, int]]:
    h, w = labels.shape
    pairs: set[tuple[int, int]] = set()
    for y in range(h):
        for x in range(w):
            for nx, ny in ((x + 1, y), (x, y + 1)):
                if nx < w and ny < h:
                    a, b = int(labels[y, x]), int(labels[ny, nx])
                    if a >= 0 and b >= 0 and a != b:
                        pairs.add((a, b))
                        pairs.add((b, a))
    return pairs


def check_invariants(grid: TerrainGrid, rm: RegionMap) -> None:
    land = grid.cells != int(W)
    assert np.array_equal(rm.labels >= 0, land)
    assert sum(r.cell_count for r in rm.regions) == int(land.sum())
    for r in rm.regions:
        assert r.id == rm.regions.index(r)
        assert r.cell_count > 0
        assert sum(r.terrain_counts) == r.cell_count
        assert r.count(W) == 0
        assert is_connected(rm.labels, r.id)
        assert r.id not in rm.neighbors_of(r.id)
    edges = {(a, b) for a, ns in enumerate(rm.neighbors) for b in ns}
    assert edges == brute_force_adjacency(rm.labels)


def test_all_water_has_no_regions() -> None:
    rm = build_regions(block(5, 5, W), seed=0)
    assert rm.regions == ()
    assert rm.region_at(2, 2) is None


def test_single_block_splits_into_expected_count() -> None:
    grid = block(10, 10)
    rm = build_regions(grid, seed=1, target_cells_per_region=25)
    assert len(rm.regions) == 4
    check_invariants(grid, rm)


def test_small_landmass_gets_one_region() -> None:
    grid = block(3, 3)
    rm = build_regions(grid, seed=1)
    assert len(rm.regions) == 1
    assert rm.regions[0].cell_count == 9
    assert rm.neighbors_of(0) == frozenset()


def test_target_larger_than_land_and_target_of_one() -> None:
    grid = block(4, 3)
    assert len(build_regions(grid, seed=0, target_cells_per_region=1).regions) == 12
    assert len(build_regions(grid, seed=0, target_cells_per_region=10_000).regions) == 1


def test_islands_are_separate_landmasses_with_no_land_adjacency() -> None:
    grid = grid_of(
        [
            [P, P, W, F, F],
            [P, P, W, F, F],
        ]
    )
    rm = build_regions(grid, seed=3, target_cells_per_region=2)
    check_invariants(grid, rm)
    assert {r.landmass for r in rm.regions} == {0, 1}
    for r in rm.regions:
        assert all(rm.regions[n].landmass == r.landmass for n in rm.neighbors_of(r.id))
    assert any(r.coastal for r in rm.regions_on_landmass(0))
    assert any(r.coastal for r in rm.regions_on_landmass(1))
    assert all(r.dominant_terrain == P for r in rm.regions_on_landmass(0))
    assert all(r.dominant_terrain == F for r in rm.regions_on_landmass(1))


def test_diagonal_land_is_not_connected() -> None:
    grid = grid_of([[P, W], [W, P]])
    rm = build_regions(grid, seed=0)
    assert len(rm.regions) == 2
    assert rm.neighbors_of(0) == frozenset()


def test_coastal_flag() -> None:
    inland = build_regions(block(5, 5), seed=0)
    assert not inland.regions[0].coastal
    framed = block(7, 7, water_border=True)
    rm = build_regions(framed, seed=0, target_cells_per_region=1000)
    assert rm.regions[0].coastal
    big = block(31, 31, water_border=True)
    rm = build_regions(big, seed=0, target_cells_per_region=16)
    assert any(r.coastal for r in rm.regions)
    assert any(not r.coastal for r in rm.regions)


def grow_row(row: list[Terrain], seeds: list[int]) -> list[int]:
    grid = grid_of([row])
    labels = np.full(grid.cells.shape, -1, dtype=np.int32)
    xs = np.arange(len(row), dtype=np.intp)
    ys = np.zeros(len(row), dtype=np.intp)
    landmass_of = np.zeros(grid.cells.shape, dtype=np.int32)
    grow_regions(grid.cells, landmass_of, 0, xs, ys, seeds, 0, labels)
    return labels[0].tolist()


def test_borders_shift_to_the_far_side_of_mountains() -> None:
    flat = grow_row([P] * 9, seeds=[0, 8])
    ridge = grow_row([P, P, P, M, P, P, P, P, P], seeds=[0, 8])
    assert flat == [0, 0, 0, 0, 0, 1, 1, 1, 1]  # equidistant cell goes to the first seed
    assert ridge == [0, 0, 0, 0, 1, 1, 1, 1, 1]  # climbing the ridge is costly, so cell 4 flips


def test_deterministic_per_seed() -> None:
    grid = block(30, 30)
    a = build_regions(grid, seed=42, target_cells_per_region=40)
    b = build_regions(grid, seed=42, target_cells_per_region=40)
    assert np.array_equal(a.labels, b.labels)
    assert a.regions == b.regions
    assert a.neighbors == b.neighbors


def test_seed_changes_layout() -> None:
    grid = block(30, 30)
    layouts = {
        build_regions(grid, seed=s, target_cells_per_region=40).labels.tobytes() for s in range(5)
    }
    assert len(layouts) >= 3


def test_region_at_and_bounds() -> None:
    grid = grid_of([[W, P]])
    rm = build_regions(grid, seed=0)
    assert rm.region_at(0, 0) is None
    region = rm.region_at(1, 0)
    assert region is not None
    assert region.centroid == (1.0, 0.0)
    with pytest.raises(IndexError):
        rm.region_at(2, 0)
    with pytest.raises(IndexError):
        rm.region_at(0, -1)


def test_labels_read_only() -> None:
    rm = build_regions(block(3, 3), seed=0)
    with pytest.raises(ValueError, match="read-only"):
        rm.labels[0, 0] = 5


def test_dominant_terrain_tie_goes_to_lowest_value() -> None:
    grid = grid_of([[P, F]])
    rm = build_regions(grid, seed=0, target_cells_per_region=100)
    assert rm.regions[0].dominant_terrain == P


def test_invalid_target() -> None:
    with pytest.raises(ValueError, match="target_cells_per_region"):
        build_regions(block(3, 3), seed=0, target_cells_per_region=0)


@settings(max_examples=60, deadline=None)
@given(
    st.integers(1, 14),
    st.integers(1, 14),
    st.integers(0, 2**32 - 1),
    st.integers(0, 2**32 - 1),
    st.integers(1, 30),
)
def test_invariants_on_random_maps(w: int, h: int, map_seed: int, seed: int, target: int) -> None:
    rng = np.random.default_rng(map_seed)
    cells = rng.integers(0, len(Terrain), size=(h, w), dtype=np.uint8)
    grid = TerrainGrid(cells)
    rm = build_regions(grid, seed=seed, target_cells_per_region=target)
    check_invariants(grid, rm)
    again = build_regions(grid, seed=seed, target_cells_per_region=target)
    assert np.array_equal(rm.labels, again.labels)


def test_large_landmass_uses_sampled_seed_candidates() -> None:
    grid = block(70, 60)  # 4200 cells > candidate cap, so seeds come from a random subset
    rm = build_regions(grid, seed=7, target_cells_per_region=100)
    assert len(rm.regions) == 42
    check_invariants(grid, rm)
    again = build_regions(grid, seed=7, target_cells_per_region=100)
    assert np.array_equal(rm.labels, again.labels)


@settings(max_examples=40, deadline=None)
@given(
    st.integers(8, 20),
    st.integers(8, 20),
    st.integers(0, 2**32 - 1),
    st.integers(0, 2**32 - 1),
    st.integers(5, 30),
)
def test_invariants_with_sampled_seed_candidates(
    w: int, h: int, map_seed: int, seed: int, target: int
) -> None:
    rng = np.random.default_rng(map_seed)
    grid = TerrainGrid(rng.integers(1, len(Terrain), size=(h, w), dtype=np.uint8))
    with patch.object(regions_module, "_MIN_SEED_CANDIDATES", 4):  # force the subsample path
        rm = build_regions(grid, seed=seed, target_cells_per_region=target)
    check_invariants(grid, rm)


def test_many_islands_is_fast_and_correct() -> None:
    cells = np.zeros((60, 60), dtype=np.uint8)
    cells[::2, ::2] = int(P)  # 900 one-cell islands
    grid = TerrainGrid(cells)
    rm = build_regions(grid, seed=0)
    assert len(rm.regions) == 900
    assert {r.landmass for r in rm.regions} == set(range(900))
    check_invariants(grid, rm)


def test_region_count_is_capped() -> None:
    grid = block(150, 150)
    with pytest.raises(ValueError, match="would create"):
        build_regions(grid, seed=0, target_cells_per_region=1)
    assert MAX_REGIONS == 20_000
