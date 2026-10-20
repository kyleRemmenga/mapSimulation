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


def two_islands(gap: int, *, vertical: bool = False) -> RegionMap:
    """Two 10x10 islands ``gap`` water cells apart (one region each); vertical = stacked."""
    cells = np.zeros((10, 20 + gap), dtype=np.uint8)
    cells[:, :10] = PLAINS
    cells[:, 10 + gap :] = PLAINS
    return layout(cells.T.copy() if vertical else cells)


def linked(regions: RegionMap, distance: float) -> set[tuple[int, int]]:
    links = compute_sea_links(regions, distance)
    return {(a, b) for a, others in enumerate(links) for b in others}


# ---- the distance rule -------------------------------------------------------------------------


@pytest.mark.parametrize("vertical", [False, True])
@pytest.mark.parametrize("gap", [1, 2, 5, 12])
def test_islands_link_exactly_when_the_boat_route_fits_in_range(gap: int, vertical: bool) -> None:
    regions = two_islands(gap, vertical=vertical)
    assert len(regions.regions) == 2
    route = gap + 1  # gap water cells plus the landing
    assert linked(regions, route) == {(0, 1), (1, 0)}
    assert linked(regions, route - 1) == set()  # one cell short of the route
    assert linked(regions, route + 20) == {(0, 1), (1, 0)}


@pytest.mark.parametrize("vertical", [False, True])
def test_a_gap_one_cell_wider_than_the_range_is_not_crossed(vertical: bool) -> None:
    assert linked(two_islands(10, vertical=vertical), 10) == set()
    assert linked(two_islands(10, vertical=vertical), 11) == {(0, 1), (1, 0)}


def test_an_l_shaped_route_costs_the_manhattan_distance() -> None:
    cells = np.zeros((14, 14), dtype=np.uint8)
    cells[0:5, 0:5] = PLAINS  # top-left island
    cells[8:13, 8:13] = PLAINS  # bottom-right island: nearest corners (4,4) and (8,8)
    regions = layout(cells)
    assert len(regions.regions) == 2
    assert linked(regions, 7) == set()
    assert linked(regions, 8) == {(0, 1), (1, 0)}  # 4 across + 4 down


def test_landmasses_touching_only_at_a_corner_are_two_moves_apart() -> None:
    cells = np.zeros((10, 10), dtype=np.uint8)
    cells[0:5, 0:5] = PLAINS
    cells[5:10, 5:10] = PLAINS  # shares only the diagonal (4,4)-(5,5)
    regions = layout(cells)
    assert len(regions.regions) == 2
    assert linked(regions, 2) == {(0, 1), (1, 0)}


def test_a_tie_in_the_flood_cannot_hide_a_link_across_a_one_cell_strait() -> None:
    """The water cell is claimed by one coast first; the other must still be linked."""
    cells = np.zeros((10, 10), dtype=np.uint8)
    for x, y in ((4, 4), (5, 4), (4, 5)):  # landmass 1: C above the strait, A beside it
        cells[y, x] = PLAINS
    for x, y in ((6, 5), (7, 5)):  # landmass 2: B across the one-cell strait at (5, 5)
        cells[y, x] = PLAINS
    regions = layout(cells, target=1)  # every land cell is its own region
    ids = {
        name: regions.region_at(x, y).id  # type: ignore[union-attr]
        for name, (x, y) in {"A": (4, 5), "C": (5, 4), "B": (6, 5)}.items()
    }
    pairs = linked(regions, 25)
    assert (ids["A"], ids["B"]) in pairs  # missed before the fix: C claimed the strait first
    assert (ids["C"], ids["B"]) in pairs


@settings(max_examples=40, deadline=None)
@given(st.integers(8, 24), st.integers(8, 24), st.integers(0, 2**32 - 1))
def test_regions_of_different_landmasses_sharing_a_water_cell_are_always_linked(
    w: int, h: int, seed: int
) -> None:
    rng = np.random.default_rng(seed)
    cells = (rng.random((h, w)) < 0.45).astype(np.uint8)
    regions = layout(cells, target=4)
    links = compute_sea_links(regions, 4)
    labels = regions.labels
    for y in range(h):
        for x in range(w):
            if labels[y, x] >= 0:
                continue
            around = {
                int(labels[ny, nx])
                for nx, ny in ((x + 1, y), (x - 1, y), (x, y + 1), (x, y - 1))
                if 0 <= nx < w and 0 <= ny < h and labels[ny, nx] >= 0
            }
            for a in around:
                for b in around:
                    if a != b and regions.regions[a].landmass != regions.regions[b].landmass:
                        assert b in links[a]


def test_range_below_two_or_zero_disables_sea_travel() -> None:
    regions = two_islands(1)
    assert linked(regions, 0) == set()
    assert linked(regions, 1) == set()
    assert linked(regions, 2) == {(0, 1), (1, 0)}


def test_all_water_is_navigable_including_inland_lakes() -> None:
    """Design decision: people may cross any water. An island in an inland lake is reachable."""
    cells = np.full((30, 30), PLAINS, dtype=np.uint8)
    cells[8:22, 8:22] = 0  # an inland lake, entirely surrounded by the continent
    cells[13:17, 13:17] = PLAINS  # an islet in the middle of it
    regions = layout(cells, target=60)
    islet = regions.region_at(14, 14)
    assert islet is not None
    shore = {r.id for r in regions.regions if r.landmass != islet.landmass}
    assert shore
    links = compute_sea_links(regions, 25)
    assert links[islet.id] & shore  # the islet is boat-reachable from the mainland shore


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


# ---- exactness against a true shortest-water-path search ------------------


def _blob(rng: np.random.Generator, cells: np.ndarray, cx: int, cy: int, size: int) -> None:
    """Grow an irregular, connected landmass by a random walk (fingers and bays included)."""
    h, w = cells.shape
    x, y = cx, cy
    for _ in range(size):
        cells[y, x] = PLAINS
        dx, dy = ((1, 0), (-1, 0), (0, 1), (0, -1))[int(rng.integers(4))]
        x, y = min(max(x + dx, 0), w - 1), min(max(y + dy, 0), h - 1)


def _true_boat_distance(cells: np.ndarray, labels: np.ndarray) -> int | None:
    """Fewest moves from one landmass's cells to the other's, moving through water only."""
    from collections import deque

    h, w = cells.shape
    land = cells > 0
    seen = np.zeros_like(land)
    comp = np.zeros(cells.shape, dtype=np.int32)
    n = 0
    for sy in range(h):
        for sx in range(w):
            if land[sy, sx] and not comp[sy, sx]:
                n += 1
                stack = [(sx, sy)]
                comp[sy, sx] = n
                while stack:
                    x, y = stack.pop()
                    for nx, ny in ((x + 1, y), (x - 1, y), (x, y + 1), (x, y - 1)):
                        if 0 <= nx < w and 0 <= ny < h and land[ny, nx] and not comp[ny, nx]:
                            comp[ny, nx] = n
                            stack.append((nx, ny))
    if n != 2:
        return None
    queue: deque[tuple[int, int, int]] = deque(
        (x, y, 0) for y in range(h) for x in range(w) if comp[y, x] == 1
    )
    for x, y, _ in queue:
        seen[y, x] = True
    while queue:
        x, y, d = queue.popleft()
        for nx, ny in ((x + 1, y), (x - 1, y), (x, y + 1), (x, y - 1)):
            if not (0 <= nx < w and 0 <= ny < h) or seen[ny, nx]:
                continue
            if comp[ny, nx] == 2:
                return d + 1
            if not land[ny, nx]:
                seen[ny, nx] = True
                queue.append((nx, ny, d + 1))
    return None


@settings(max_examples=120, deadline=None)
@given(st.integers(0, 2**32 - 1), st.integers(2, 14))
def test_two_landmasses_are_linked_exactly_when_a_boat_can_cross_in_range(
    seed: int, distance: int
) -> None:
    rng = np.random.default_rng(seed)
    cells = np.zeros((26, 26), dtype=np.uint8)
    _blob(rng, cells, int(rng.integers(3, 23)), int(rng.integers(3, 23)), 60)
    _blob(rng, cells, int(rng.integers(3, 23)), int(rng.integers(3, 23)), 60)
    regions = layout(cells, target=7)
    truth = _true_boat_distance(cells, regions.labels)
    if truth is None:  # the blobs merged (or one is empty): not a two-landmass map
        return
    cross = {
        (a, b)
        for a, b in linked(regions, distance)
        if regions.regions[a].landmass != regions.regions[b].landmass
    }
    assert bool(cross) == (truth <= distance), f"true distance {truth}, range {distance}"


def test_gaps_give_each_links_boat_distance_and_agree_with_the_links() -> None:
    from mapsimulation.sea import compute_sea_gaps, links_from_gaps

    for gap in (1, 3, 6):
        regions = two_islands(gap)
        gaps = compute_sea_gaps(regions, 8)
        assert gaps, "two islands a few cells apart are linked"
        assert all(a < b for a, b in gaps)
        assert min(gaps.values()) == gap + 1, "the boat distance counts the water crossed plus one"
        assert links_from_gaps(len(regions.regions), gaps) == compute_sea_links(regions, 8)
    assert compute_sea_gaps(two_islands(1), 1) == {}


# ---- bridges: far-off islands are joined, but only as far as needed ------------------------


def three_islands(first: int, second: int) -> RegionMap:
    """Three 10x10 islands in a row with ``first`` then ``second`` water cells between them."""
    cells = np.zeros((10, 30 + first + second), dtype=np.uint8)
    cells[:, :10] = PLAINS
    cells[:, 10 + first : 20 + first] = PLAINS
    cells[:, 20 + first + second :] = PLAINS
    return layout(cells)


def test_a_bridge_joins_islands_the_range_leaves_apart() -> None:
    from mapsimulation.sea import compute_sea_gaps

    regions = two_islands(30)
    assert compute_sea_gaps(regions, 10) == {}
    assert compute_sea_gaps(regions, 10, 20) == {}  # 31 cells: beyond range + bridge (30)
    assert compute_sea_gaps(regions, 10, 21) == {(0, 1): 31}


def test_a_bridge_adds_only_the_crossings_that_join_separate_groups() -> None:
    from mapsimulation.sea import compute_sea_gaps

    regions = three_islands(4, 30)
    near = compute_sea_gaps(regions, 10)
    assert len(near) == 1  # the first two islands only
    bridged = compute_sea_gaps(regions, 10, 40)
    assert set(near) < set(bridged)
    assert len(bridged) == 2
    assert all(bridged[k] == v for k, v in near.items())  # in-range links are untouched


@given(first=st.integers(1, 12), second=st.integers(1, 40), bridge=st.floats(0, 60))
@settings(deadline=None, max_examples=40)
def test_bridges_never_change_links_within_range(first: int, second: int, bridge: float) -> None:
    from mapsimulation.sea import compute_sea_gaps

    regions = three_islands(first, second)
    base = compute_sea_gaps(regions, 10)
    bridged = compute_sea_gaps(regions, 10, bridge)
    assert {k: v for k, v in bridged.items() if v <= 10} == base
    assert all(v <= 10 + bridge for v in bridged.values())


def test_no_bridge_when_sea_travel_is_off() -> None:
    from mapsimulation.sea import compute_sea_gaps

    assert compute_sea_gaps(two_islands(3), 0, 50) == {}
