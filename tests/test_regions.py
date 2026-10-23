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


def check_invariants(grid: TerrainGrid, rm: RegionMap, *, crossings: bool = False) -> None:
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
    touching = brute_force_adjacency(rm.labels)
    if crossings:  # the natural layout also joins regions facing each other across a river
        assert touching <= edges
        assert all(rm.regions[a].landmass == rm.regions[b].landmass for a, b in edges - touching)
        assert all((b, a) in edges for a, b in edges)
    else:
        assert edges == touching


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


# --- layouts and border strength -------------------------------------------------------------

# Classic region layout is what every saved project relies on; these pin it byte-for-byte.
# The grids come from `mapgen`, so a change to map generation re-pins them; a change to
# `regions.py` must never need to.
CLASSIC_FINGERPRINTS = {
    ("continent", 1): "ff0d668a05b0c8c7",
    ("continent", 2): "44107fa1a8593f50",
    ("islands", 1): "6c950a19163e1dba",
    ("islands", 2): "42f3ac2d561fda54",
    ("mountainous", 1): "af9e2baab4a20934",
    ("mountainous", 2): "bc60763155b12bec",
    ("river_valley", 1): "6617304eef846487",
    ("river_valley", 2): "073f123aa5188ea1",
}


@pytest.mark.parametrize(("template", "seed"), sorted(CLASSIC_FINGERPRINTS))
def test_classic_layout_is_pinned(template: str, seed: int) -> None:
    from mapsimulation.mapgen import Template, generate_terrain

    grid = generate_terrain(Template(template), 80, 56, seed)
    rm = build_regions(grid, seed=seed, target_cells_per_region=40)
    assert rm.fingerprint() == CLASSIC_FINGERPRINTS[(template, seed)]


def test_unknown_layout_is_rejected() -> None:
    with pytest.raises(ValueError, match="layout"):
        build_regions(block(10, 10), seed=0, layout=99)


def ridge_grid(ridge_x: int) -> TerrainGrid:
    cells = np.full((20, 60), int(P), dtype=np.uint8)
    cells[:, ridge_x : ridge_x + 2] = int(M)
    return TerrainGrid(cells)


def ridge_borders(layout: int) -> tuple[int, int]:
    on = total = 0
    for ridge_x in (20, 24, 28, 33):
        for seed in range(6):
            rm = build_regions(
                ridge_grid(ridge_x), seed=seed, target_cells_per_region=300, layout=layout
            )
            row = rm.labels[10]
            changes = [x for x in range(59) if row[x] != row[x + 1]]
            total += len(changes)
            on += sum(1 for x in changes if ridge_x - 1 <= x <= ridge_x + 2)
    return on, total


def test_natural_layout_puts_borders_on_ridges() -> None:
    classic_on, _ = ridge_borders(1)
    natural_on, total = ridge_borders(2)
    assert natural_on >= classic_on + 8
    assert natural_on * 3 >= total  # a third of all borders sit on the ridge


def test_natural_layout_is_deterministic_and_covers_land() -> None:
    grid = ridge_grid(24)
    a = build_regions(grid, seed=3, target_cells_per_region=100, layout=2)
    b = build_regions(grid, seed=3, target_cells_per_region=100, layout=2)
    assert a.fingerprint() == b.fingerprint()
    assert a.barriers == b.barriers
    check_invariants(grid, a, crossings=True)


def test_barrier_across_mountain_wall_is_strong_and_open_plain_is_free() -> None:
    cells = np.full((6, 6), int(P), dtype=np.uint8)
    cells[:, 2:4] = int(M)
    labels = np.zeros((6, 6), dtype=np.int32)
    labels[:, 3:] = 1
    strength = regions_module._border_strengths(cells, labels, 2)  # pyright: ignore[reportPrivateUsage]
    assert strength[(0, 1)] == pytest.approx(1.0)
    flat = regions_module._border_strengths(  # pyright: ignore[reportPrivateUsage]
        np.full((6, 6), int(P), dtype=np.uint8), labels, 2
    )
    assert flat[(0, 1)] == 0.0


def test_barrier_lookup_is_symmetric_and_defaults_open() -> None:
    rm = build_regions(ridge_grid(24), seed=1, target_cells_per_region=100, layout=2)
    for (a, b), value in rm.barriers.items():
        assert a < b
        assert b in rm.neighbors[a]
        assert 0.0 <= value <= 1.0
        assert rm.barrier(a, b) == rm.barrier(b, a) == value
    assert rm.barrier(0, 0) == 0.0


def test_river_crossing_makes_neighbours_with_a_river_barrier() -> None:
    cells = np.full((8, 20), int(P), dtype=np.uint8)
    cells[:7, 9] = int(W)  # a one-cell river with a ford at the bottom: one landmass
    crossings = rivers = 0
    for seed in range(8):
        rm = build_regions(TerrainGrid(cells), seed=seed, target_cells_per_region=40, layout=2)
        for y in range(7):
            a, b = int(rm.labels[y, 8]), int(rm.labels[y, 10])
            if a != b:
                crossings += 1
                assert b in rm.neighbors[a]
                rivers += rm.barrier(a, b) == regions_module.RIVER_BARRIER
    assert crossings > 0
    assert rivers > 0  # a pair that only the river joins is marked as a crossing


@pytest.mark.parametrize("template", ["continent", "islands", "mountainous", "river_valley"])
def test_natural_layout_keeps_region_sizes_balanced(template: str) -> None:
    from mapsimulation.mapgen import Template, generate_terrain

    grid = generate_terrain(Template(template), 128, 128, 2)
    rm = build_regions(grid, seed=2, target_cells_per_region=60, layout=2)
    check_invariants(grid, rm, crossings=True)
    assert max(r.cell_count for r in rm.regions) <= 4 * 60


# --- layout 3: only real rivers are crossings ---------------------------------------------------


def river_cells(cells: NDArray[np.uint8]) -> NDArray[np.bool_]:
    return regions_module._river_cells(cells)  # pyright: ignore[reportPrivateUsage]


def test_a_long_thin_line_of_water_is_a_river() -> None:
    cells = np.full((12, 20), int(P), dtype=np.uint8)
    cells[:8, 9] = int(W)
    assert river_cells(cells)[:8, 9].all()
    assert river_cells(cells).sum() == 8


def test_a_short_inlet_or_a_pool_is_not_a_river() -> None:
    cells = np.full((12, 20), int(P), dtype=np.uint8)
    cells[:3, 4] = int(W)  # an inlet three cells long
    cells[8, 14] = int(W)  # a one-cell pool
    assert not river_cells(cells).any()


def test_open_water_is_not_a_river_and_a_river_stops_where_the_sea_begins() -> None:
    cells = np.full((16, 20), int(P), dtype=np.uint8)
    cells[10:, :] = int(W)  # the sea along the bottom
    cells[:10, 9] = int(W)  # a river running into it
    found = river_cells(cells)
    assert found[:9, 9].all()
    assert not found[11:, :].any()  # (open water, wide)


def test_layout_3_joins_across_a_river_but_not_a_short_cut() -> None:
    def crossings(cells: NDArray[np.uint8], layout: int) -> int:
        total = 0
        for seed in range(8):
            rm = build_regions(
                TerrainGrid(cells), seed=seed, target_cells_per_region=40, layout=layout
            )
            for y in range(cells.shape[0]):
                a, b = int(rm.labels[y, 8]), int(rm.labels[y, 10])
                total += (
                    a >= 0
                    and b >= 0
                    and a != b
                    and b in rm.neighbors[a]
                    and rm.barrier(a, b) == regions_module.RIVER_BARRIER
                )
        return total

    river = np.full((8, 20), int(P), dtype=np.uint8)
    river[:7, 9] = int(W)
    assert crossings(river, 3) > 0
    pool = np.full((8, 20), int(P), dtype=np.uint8)
    pool[:5, 9] = int(W)  # a five-cell cut (one short of a river) with a ford at the bottom
    assert crossings(pool, 2) > 0  # (layout 2 joins across it)
    assert crossings(pool, 3) == 0


def test_layout_3_differs_from_layout_2_only_where_crossings_do() -> None:
    cells = np.full((12, 20), int(P), dtype=np.uint8)
    cells[4:6, 9] = int(W)
    two = build_regions(TerrainGrid(cells), seed=1, target_cells_per_region=40, layout=2)
    three = build_regions(TerrainGrid(cells), seed=1, target_cells_per_region=40, layout=3)
    assert (two.labels == three.labels).all()  # (the same regions)
    assert two.fingerprint() == three.fingerprint()


def test_a_sea_along_the_map_edge_is_not_a_river() -> None:
    cells = np.full((20, 20), int(P), dtype=np.uint8)
    cells[:2, :] = int(W)  # a two-deep sea along the top edge
    assert not river_cells(cells).any()


def test_switching_between_layouts_2_and_3_needs_consent_once_history_exists() -> None:
    from dataclasses import replace

    from mapsimulation.project import ProjectError
    from test_layout import simulated

    p = simulated()
    p = p.modified(config=replace(p.config, layout_version=2), discard_history=True)
    p = p.modified(config=replace(p.config, layout_version=2))
    from mapsimulation.sim.run import fill_peoples, simulate_project

    p = simulate_project(fill_peoples(p, 3))
    assert p.has_region_references()
    with pytest.raises(ProjectError):
        p.modified(config=replace(p.config, layout_version=3))
    assert p.modified(config=replace(p.config, layout_version=3), discard_history=True).events == ()


def test_a_river_kept_from_a_picture_is_a_river_to_layout_3() -> None:
    from io import BytesIO

    from PIL import Image

    from mapsimulation.mapgrid import DEFAULT_PALETTE, grid_from_image_bytes

    img = Image.new("RGB", (200, 160), DEFAULT_PALETTE[Terrain.PLAINS])
    for y in range(110):  # (it stops short of the edge, so the land is one landmass either side)
        img.putpixel((101, y), DEFAULT_PALETTE[Terrain.WATER])
    buf = BytesIO()
    img.save(buf, format="PNG")
    grid = grid_from_image_bytes(buf.getvalue(), max_dimension=50, keep_rivers=True)
    assert river_cells(grid.cells).sum() >= 25  # the whole line, not a few stray cells
    rm = build_regions(grid, seed=1, target_cells_per_region=40, layout=3)
    assert any(rm.barrier(a, b) > 0 for a in range(len(rm.regions)) for b in rm.neighbors[a])
