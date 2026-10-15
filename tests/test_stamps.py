import contextlib
import time
from typing import cast

import numpy as np
import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from mapsimulation.mapgen import Template, generate_terrain
from mapsimulation.mapgrid import Terrain, TerrainGrid
from mapsimulation.stamps import (
    MAX_POINTS,
    MAX_SIZE,
    StampError,
    StampKind,
    stamp_cells,
)

KINDS = list(StampKind)
W, H = 60, 40


def land_grid() -> TerrainGrid:
    return TerrainGrid(np.full((H, W), Terrain.PLAINS, dtype=np.uint8))


def sea_grid() -> TerrainGrid:
    return TerrainGrid(np.full((H, W), Terrain.WATER, dtype=np.uint8))


@pytest.mark.parametrize("kind", KINDS)
def test_deterministic(kind: StampKind) -> None:
    grid = generate_terrain(Template.CONTINENT, 80, 60, 4)
    pts = [(30, 30), (40, 34)]
    assert stamp_cells(grid, kind, pts, 8, 1) == stamp_cells(grid, kind, pts, 8, 1)


def test_seed_changes_the_shape() -> None:
    pts = [(30, 20), (40, 24)]
    shapes = {
        frozenset(stamp_cells(land_grid(), StampKind.LAKE, pts, 8, seed)) for seed in range(5)
    }
    assert len(shapes) > 1


@pytest.mark.parametrize("kind", KINDS)
@given(
    points=st.lists(
        st.tuples(st.integers(0, W - 1), st.integers(0, H - 1)), min_size=1, max_size=12
    ),
    size=st.integers(1, 12),
    seed=st.integers(0, 2**63 - 1),
)
@settings(max_examples=25, deadline=None)
def test_only_in_bounds_cells_that_actually_change(
    kind: StampKind, points: list[tuple[int, int]], size: int, seed: int
) -> None:
    grid = generate_terrain(Template.CONTINENT, W, H, 2)
    cells = stamp_cells(grid, kind, points, size, seed)
    for (x, y), terrain in cells.items():
        assert grid.in_bounds(x, y)
        assert grid.at(x, y) != terrain


def test_lake_makes_water_on_land() -> None:
    cells = stamp_cells(land_grid(), StampKind.LAKE, [(30, 20)], 6, 1)
    assert cells
    assert set(cells.values()) == {Terrain.WATER}
    assert (30, 20) in cells


def test_mountains_and_forests_and_deserts_stay_on_land() -> None:
    for kind in (StampKind.MOUNTAINS, StampKind.FOREST, StampKind.DESERT):
        assert stamp_cells(sea_grid(), kind, [(30, 20), (40, 20)], 6, 1) == {}


def test_mountain_range_follows_the_drag_path() -> None:
    cells = stamp_cells(land_grid(), StampKind.MOUNTAINS, [(5, 20), (55, 20)], 4, 1)
    assert set(cells.values()) <= {Terrain.MOUNTAIN, Terrain.SNOW}
    xs = [x for x, _ in cells]
    assert min(xs) <= 8
    assert max(xs) >= 52
    assert all(abs(y - 20) <= 5 for _, y in cells)


def test_island_rises_from_the_sea_only() -> None:
    cells = stamp_cells(sea_grid(), StampKind.ISLAND, [(30, 20)], 8, 3)
    assert cells
    assert set(cells.values()) <= {Terrain.PLAINS, Terrain.FOREST}
    assert stamp_cells(land_grid(), StampKind.ISLAND, [(30, 20)], 8, 3) == {}


def test_river_is_a_connected_water_ribbon() -> None:
    cells = stamp_cells(land_grid(), StampKind.RIVER, [(5, 5), (50, 30)], 4, 7)
    assert set(cells.values()) == {Terrain.WATER}
    xs = sorted({x for x, _ in cells})
    assert xs[0] <= 6
    assert xs[-1] >= 49
    assert set(range(xs[0], xs[-1] + 1)) == set(xs)  # no gaps along the drag direction


def test_bad_requests_are_refused() -> None:
    grid = land_grid()
    with pytest.raises(StampError):
        stamp_cells(grid, StampKind.LAKE, [], 5, 1)
    with pytest.raises(StampError):
        stamp_cells(grid, StampKind.LAKE, [(0, 0)] * (MAX_POINTS + 1), 5, 1)
    with pytest.raises(StampError):
        stamp_cells(grid, StampKind.LAKE, [(0, 0)], 0, 1)
    with pytest.raises(StampError):
        stamp_cells(grid, StampKind.LAKE, [(0, 0)], MAX_SIZE + 1, 1)
    with pytest.raises(StampError):
        stamp_cells(grid, StampKind.LAKE, [(W, 0)], 5, 1)
    with pytest.raises(StampError, match="unknown"):
        stamp_cells(grid, cast("StampKind", "nonsense"), [(0, 0)], 5, 1)


def test_huge_stamp_is_refused_not_truncated() -> None:
    big = TerrainGrid(np.full((300, 300), Terrain.PLAINS, dtype=np.uint8))
    pts = [(x, 150) for x in range(10, 290, 20)]
    with pytest.raises(StampError, match="more than"):
        stamp_cells(big, StampKind.LAKE, pts, MAX_SIZE, 1)


def test_long_zigzag_drags_are_refused_quickly() -> None:
    big = TerrainGrid(np.full((512, 512), Terrain.PLAINS, dtype=np.uint8))
    zigzag = [(0, 0) if i % 2 == 0 else (511, 511) for i in range(MAX_POINTS)]
    start = time.perf_counter()
    with pytest.raises(StampError, match="too long"):
        stamp_cells(big, StampKind.LAKE, zigzag, MAX_SIZE, 1)
    assert time.perf_counter() - start < 2.0


def test_the_longest_allowed_drag_finishes_quickly() -> None:
    big = TerrainGrid(np.full((512, 512), Terrain.PLAINS, dtype=np.uint8))
    path = [(x, 256) for x in range(0, 500, 25)]
    start = time.perf_counter()
    with contextlib.suppress(StampError):  # too many cells is a fine answer; taking long is not
        stamp_cells(big, StampKind.MOUNTAINS, path, MAX_SIZE, 1)
    assert time.perf_counter() - start < 5.0


def test_a_dragged_river_keeps_its_endpoints() -> None:
    cells = stamp_cells(land_grid(), StampKind.RIVER, [(5, 5), (5, 35)], 12, 3)
    assert (5, 5) in cells
    assert (5, 35) in cells
