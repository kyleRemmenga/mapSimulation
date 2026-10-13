import time

import numpy as np
import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from mapsimulation.mapgrid import Terrain, TerrainGrid
from mapsimulation.regions import RegionMap, build_regions
from mapsimulation.sea import compute_sea_links

PLAINS = int(Terrain.PLAINS)


def layout(cells: np.ndarray, target: int = 10_000) -> RegionMap:
    return build_regions(TerrainGrid(cells), seed=0, target_cells_per_region=target)


def two_islands(gap: int) -> RegionMap:
    """Two 10x10 islands separated by ``gap`` water columns (one region each)."""
    cells = np.zeros((10, 20 + gap), dtype=np.uint8)
    cells[:, :10] = PLAINS
    cells[:, 10 + gap :] = PLAINS
    return layout(cells)


def linked(regions: RegionMap, distance: float) -> set[tuple[int, int]]:
    links = compute_sea_links(regions, distance)
    return {(a, b) for a, others in enumerate(links) for b in others}


# ---- the distance rule -------------------------------------------------------------------------


@pytest.mark.parametrize("gap", [1, 2, 5, 12])
def test_islands_link_exactly_when_the_boat_route_fits_in_range(gap: int) -> None:
    regions = two_islands(gap)
    assert len(regions.regions) == 2
    route = gap + 1  # gap water cells plus the landing
    assert linked(regions, route) == {(0, 1), (1, 0)}
    assert linked(regions, route - 1) == set()  # one cell short of the route
    assert linked(regions, route + 20) == {(0, 1), (1, 0)}


def test_a_gap_one_cell_wider_than_the_range_is_not_crossed() -> None:
    assert linked(two_islands(10), 10) == set()
    assert linked(two_islands(10), 11) == {(0, 1), (1, 0)}


def test_range_below_two_or_zero_disables_sea_travel() -> None:
    regions = two_islands(1)
    assert linked(regions, 0) == set()
    assert linked(regions, 1) == set()
    assert linked(regions, 2) == {(0, 1), (1, 0)}


def test_no_regions_means_no_links() -> None:
    assert compute_sea_links(layout(np.zeros((5, 5), dtype=np.uint8)), 10) == ()


# ---- which regions get linked -------------------------------------------------------------------


def test_a_chain_of_islands_links_neighbours_but_not_across_a_middle_island() -> None:
    cells = np.zeros((10, 50), dtype=np.uint8)
    for left in (0, 20, 40):
        cells[:, left : left + 10] = PLAINS
    regions = layout(cells)
    assert len(regions.regions) == 3
    by_x = sorted(regions.regions, key=lambda r: r.centroid[0])
    a, b, c = (r.id for r in by_x)
    assert linked(regions, 11) == {(a, b), (b, a), (b, c), (c, b)}
    assert (a, c) not in linked(regions, 25)  # the middle island's coast claims the water between


def test_regions_on_the_same_landmass_are_never_sea_linked() -> None:
    cells = np.full((12, 40), PLAINS, dtype=np.uint8)
    cells[2:10, 10:30] = 0  # a big inland bay: land wraps around it
    regions = layout(cells, target=30)
    assert len({r.landmass for r in regions.regions}) == 1
    assert len(regions.regions) > 3
    nothing: tuple[frozenset[int], ...] = tuple(frozenset[int]() for _ in regions.regions)
    assert compute_sea_links(regions, 50) == nothing


def test_only_coastal_regions_are_linked() -> None:
    cells = np.zeros((40, 100), dtype=np.uint8)
    cells[:, :30] = PLAINS  # a big island with inland regions
    cells[10:20, 40:50] = PLAINS
    regions = layout(cells, target=40)
    links = compute_sea_links(regions, 30)
    assert any(links)
    for region, others in zip(regions.regions, links, strict=True):
        if others:
            assert region.coastal


def test_links_are_symmetric_irreflexive_and_deterministic() -> None:
    rng = np.random.default_rng(4)
    cells = (rng.random((40, 60)) < 0.45).astype(np.uint8)
    regions = layout(cells, target=12)
    links = compute_sea_links(regions, 12)
    assert links == compute_sea_links(regions, 12)
    for a, others in enumerate(links):
        assert a not in others
        for b in others:
            assert a in links[b]
            assert regions.regions[a].landmass != regions.regions[b].landmass


def test_a_larger_range_only_adds_links() -> None:
    rng = np.random.default_rng(9)
    cells = (rng.random((40, 60)) < 0.4).astype(np.uint8)
    regions = layout(cells, target=12)
    previous: set[tuple[int, int]] = set()
    for distance in (2, 4, 8, 16, 32, 64):
        now = linked(regions, distance)
        assert previous <= now
        previous = now
    assert previous


@settings(max_examples=40, deadline=None)
@given(st.integers(8, 24), st.integers(8, 24), st.integers(0, 2**32 - 1), st.integers(2, 12))
def test_every_link_is_physically_possible(w: int, h: int, seed: int, distance: int) -> None:
    """Soundness: linked regions have cells no farther apart than the boat could go."""
    rng = np.random.default_rng(seed)
    cells = (rng.random((h, w)) < 0.4).astype(np.uint8)
    regions = layout(cells, target=6)
    for a, b in linked(regions, distance):
        ay, ax = np.nonzero(regions.labels == a)
        by, bx = np.nonzero(regions.labels == b)
        nearest = (np.abs(ax[:, None] - bx[None, :]) + np.abs(ay[:, None] - by[None, :])).min()
        assert nearest <= distance


def test_a_large_archipelago_is_fast() -> None:
    rng = np.random.default_rng(1)
    yy, xx = np.indices((256, 256))
    land = np.zeros((256, 256), dtype=bool)
    for _ in range(40):
        cx, cy, r = rng.integers(10, 246), rng.integers(10, 246), rng.integers(6, 20)
        land |= (xx - cx) ** 2 + (yy - cy) ** 2 < r * r
    regions = layout(land.astype(np.uint8), target=64)
    started = time.perf_counter()
    links = compute_sea_links(regions, 25)
    assert time.perf_counter() - started < 3.0
    assert any(links)
