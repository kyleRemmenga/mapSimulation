"""Terrain grid -> regions and their adjacency graph.

Coordinates follow ``mapgrid``: ``(x=col, y=row)``, origin top-left; arrays are
indexed ``[y, x]``. Land is split into *landmasses* (4-connected non-water
components), and each landmass is divided into contiguous *regions* by a
terrain-weighted Voronoi partition, so borders tend to follow mountains and
forests. Regions are land-adjacent only; the ``coastal`` flag marks regions that
touch water so the simulation can later model sea links between landmasses.

Everything is deterministic for a given ``(grid, seed, target_cells_per_region)``.

Behaviors worth knowing:
- Adjacency and landmasses use 4-connectivity; regions touching only diagonally are
  not neighbors.
- ``coastal`` means a 4-neighbor is water; the map edge does not count as coast.
- Region sizes are only approximately ``target_cells_per_region``: seeds are spread
  by farthest-point sampling (which favors landmass edges) and borders follow terrain
  cost, so regions can range from a single cell to a few times the target.
- The number of regions is capped at ``MAX_REGIONS``; very noisy maps (thousands of
  one-cell islands) or tiny targets raise ``ValueError`` rather than hanging.
"""

from __future__ import annotations

import hashlib
import heapq
from dataclasses import dataclass
from typing import TYPE_CHECKING

import numpy as np

from mapsimulation.mapgrid import Terrain, TerrainGrid

if TYPE_CHECKING:
    from numpy.typing import NDArray

DEFAULT_TARGET_CELLS = 64
MAX_REGIONS = 20_000

# Cost of a border-growth step *into* a cell; higher = harder to cross, so borders form there.
STEP_COST: dict[Terrain, float] = {
    Terrain.WATER: float("inf"),
    Terrain.PLAINS: 1.0,
    Terrain.FOREST: 1.5,
    Terrain.DESERT: 1.5,
    Terrain.SNOW: 2.0,
    Terrain.MOUNTAIN: 3.0,
}

_MIN_SEED_CANDIDATES = 2048
_NEIGHBORS = ((1, 0), (-1, 0), (0, 1), (0, -1))


@dataclass(frozen=True)
class Region:
    id: int
    landmass: int
    cell_count: int
    centroid: tuple[float, float]  # (x, y) in cell units
    terrain_counts: tuple[int, ...]  # indexed by Terrain value
    coastal: bool

    def count(self, terrain: Terrain) -> int:
        return self.terrain_counts[terrain]

    @property
    def dominant_terrain(self) -> Terrain:
        """Most common terrain; ties resolve to the lowest terrain value."""
        counts = np.array(self.terrain_counts)
        return Terrain(int(counts.argmax()))


@dataclass(frozen=True, eq=False)
class RegionMap:
    """Immutable partition of a grid's land into regions."""

    labels: NDArray[np.int32]  # region id per cell; -1 for water
    regions: tuple[Region, ...]  # index == region id
    neighbors: tuple[frozenset[int], ...]  # land-adjacent region ids, index == region id

    def __post_init__(self) -> None:
        frozen = self.labels.copy()
        frozen.flags.writeable = False
        object.__setattr__(self, "labels", frozen)

    @property
    def width(self) -> int:
        return int(self.labels.shape[1])

    @property
    def height(self) -> int:
        return int(self.labels.shape[0])

    def fingerprint(self) -> str:
        """Short hash identifying this exact region layout (which cell belongs to which id).

        Region ids only mean something relative to a layout. Anything that stores ids (events,
        homelands) should store this too, so it can tell when the ids no longer apply.

        It covers which cell belongs to which id, not what terrain the cells hold: a terrain
        tweak that moves no border keeps every id valid (the history is a list of facts about
        regions), though capacities, and so the *derived* populations, are recomputed from the
        new terrain. Bytes are little-endian so the value is the same on every platform.
        """
        digest = hashlib.sha256(f"{self.height}x{self.width}:".encode())
        digest.update(self.labels.astype("<i4").tobytes())
        return digest.hexdigest()[:16]

    def region_at(self, x: int, y: int) -> Region | None:
        """Region containing cell ``(x, y)``, or ``None`` for water."""
        if not (0 <= x < self.width and 0 <= y < self.height):
            msg = f"({x}, {y}) is outside the {self.width}x{self.height} map"
            raise IndexError(msg)
        label = int(self.labels[y, x])
        return None if label < 0 else self.regions[label]

    def neighbors_of(self, region_id: int) -> frozenset[int]:
        return self.neighbors[region_id]

    def regions_on_landmass(self, landmass: int) -> tuple[Region, ...]:
        return tuple(r for r in self.regions if r.landmass == landmass)


def build_regions(
    grid: TerrainGrid,
    *,
    seed: int,
    target_cells_per_region: int = DEFAULT_TARGET_CELLS,
) -> RegionMap:
    """Partition ``grid``'s land into regions of roughly ``target_cells_per_region`` cells."""
    if target_cells_per_region < 1:
        msg = "target_cells_per_region must be >= 1"
        raise ValueError(msg)
    rng = np.random.default_rng(seed)
    cells = grid.cells
    landmass_of = _label_landmasses(cells)
    sizes = np.bincount((landmass_of.ravel() + 1).astype(np.intp))[1:]  # cells per landmass
    wanted = [min(int(n), max(1, round(int(n) / target_cells_per_region))) for n in sizes]
    if sum(wanted) > MAX_REGIONS:
        msg = (
            f"target_cells_per_region={target_cells_per_region} would create {sum(wanted)} "
            f"regions (max {MAX_REGIONS}); raise the target or simplify the map"
        )
        raise ValueError(msg)

    # Group cells by landmass once (stable sort keeps row-major order within each group).
    order = np.argsort(landmass_of.ravel(), kind="stable")[int((landmass_of < 0).sum()) :]
    ys_all, xs_all = np.divmod(order, cells.shape[1])
    ends = np.cumsum(sizes)
    labels = np.full(cells.shape, -1, dtype=np.int32)
    region_landmass: list[int] = []

    start = 0
    for landmass, (k, end) in enumerate(zip(wanted, ends.tolist(), strict=True)):
        xs, ys = xs_all[start:end], ys_all[start:end]
        start = end
        seeds = _spread_seeds(xs, ys, k, rng)
        first_id = len(region_landmass)
        grow_regions(cells, landmass_of, landmass, xs, ys, seeds, first_id, labels)
        region_landmass.extend([landmass] * k)

    return _assemble(cells, labels, region_landmass)


def _label_landmasses(cells: NDArray[np.uint8]) -> NDArray[np.int32]:
    """Label 4-connected non-water components 0..n-1 (row-major discovery); water is -1."""
    height, width = cells.shape
    is_land = (cells != Terrain.WATER).tolist()
    labels = [[-1] * width for _ in range(height)]
    next_id = 0
    for y0 in range(height):
        for x0 in range(width):
            if not is_land[y0][x0] or labels[y0][x0] >= 0:
                continue
            labels[y0][x0] = next_id
            stack = [(x0, y0)]
            while stack:
                x, y = stack.pop()
                for dx, dy in _NEIGHBORS:
                    nx, ny = x + dx, y + dy
                    if (
                        0 <= nx < width
                        and 0 <= ny < height
                        and is_land[ny][nx]
                        and labels[ny][nx] < 0
                    ):
                        labels[ny][nx] = next_id
                        stack.append((nx, ny))
            next_id += 1
    return np.array(labels, dtype=np.int32).reshape(height, width)


def _spread_seeds(
    xs: NDArray[np.intp], ys: NDArray[np.intp], k: int, rng: np.random.Generator
) -> list[int]:
    """Pick ``k`` well-spread cell indices (farthest-point sampling from a random start).

    Cost is O(candidates * k), so large landmasses sample from a random subset of
    cells (at least ``4 * k``) rather than every cell.
    """
    n = len(xs)
    cap = max(_MIN_SEED_CANDIDATES, 4 * k)
    candidates = np.arange(n) if n <= cap else np.sort(rng.choice(n, size=cap, replace=False))
    px = xs[candidates].astype(np.float64)
    py = ys[candidates].astype(np.float64)
    chosen = [int(rng.integers(len(candidates)))]
    nearest = (px - px[chosen[0]]) ** 2 + (py - py[chosen[0]]) ** 2
    while len(chosen) < k:
        idx = int(nearest.argmax())  # first maximal => deterministic
        chosen.append(idx)
        nearest = np.minimum(nearest, (px - px[idx]) ** 2 + (py - py[idx]) ** 2)
    return [int(candidates[i]) for i in chosen]


def grow_regions(
    cells: NDArray[np.uint8],
    landmass_of: NDArray[np.int32],
    landmass: int,
    xs: NDArray[np.intp],
    ys: NDArray[np.intp],
    seeds: list[int],
    first_id: int,
    labels: NDArray[np.int32],
) -> None:
    """Terrain-weighted multi-source Dijkstra; the first seed to reach a cell owns it.

    Building block for ``build_regions``: writes region ids ``first_id + i`` into
    ``labels`` in place for the cells of ``landmass``. ``seeds`` index into ``xs``/``ys``,
    which must list exactly that landmass's cells; inputs are trusted, not validated.

    Growth is cell-by-cell through land, so every region is 4-connected by construction.
    """
    height, width = cells.shape
    cost = [STEP_COST[Terrain(t)] for t in range(len(Terrain))]
    heap = [(0.0, i, int(xs[s]), int(ys[s])) for i, s in enumerate(seeds)]
    heapq.heapify(heap)
    while heap:
        dist, owner, x, y = heapq.heappop(heap)
        if labels[y, x] >= 0:
            continue
        labels[y, x] = first_id + owner
        for dx, dy in _NEIGHBORS:
            nx, ny = x + dx, y + dy
            if (
                0 <= nx < width
                and 0 <= ny < height
                and landmass_of[ny, nx] == landmass
                and labels[ny, nx] < 0
            ):
                heapq.heappush(heap, (dist + cost[int(cells[ny, nx])], owner, nx, ny))


def _assemble(
    cells: NDArray[np.uint8], labels: NDArray[np.int32], region_landmass: list[int]
) -> RegionMap:
    height, width = cells.shape
    n = len(region_landmass)
    land = labels >= 0
    flat = labels[land].astype(np.intp)

    counts = np.bincount(
        flat * len(Terrain) + cells[land].astype(np.intp), minlength=n * len(Terrain)
    ).reshape(n, len(Terrain))
    sizes = counts.sum(axis=1)
    yy, xx = np.indices((height, width))
    cx = np.bincount(flat, weights=xx[land], minlength=n) / np.maximum(sizes, 1)
    cy = np.bincount(flat, weights=yy[land], minlength=n) / np.maximum(sizes, 1)

    water = ~land
    near_water = np.zeros_like(land)
    near_water[1:, :] |= water[:-1, :]
    near_water[:-1, :] |= water[1:, :]
    near_water[:, 1:] |= water[:, :-1]
    near_water[:, :-1] |= water[:, 1:]
    coastal = np.bincount(labels[land & near_water].astype(np.intp), minlength=n) > 0

    adjacent: list[set[int]] = [set() for _ in range(n)]
    for a, b in (
        (labels[:, :-1], labels[:, 1:]),
        (labels[:-1, :], labels[1:, :]),
    ):
        mask = (a != b) & (a >= 0) & (b >= 0)
        pairs: list[list[int]] = np.unique(np.stack([a[mask], b[mask]], axis=1), axis=0).tolist()
        for u, v in pairs:
            adjacent[u].add(v)
            adjacent[v].add(u)

    regions = tuple(
        Region(
            id=i,
            landmass=region_landmass[i],
            cell_count=int(sizes[i]),
            centroid=(float(cx[i]), float(cy[i])),
            terrain_counts=tuple(int(c) for c in counts[i]),
            coastal=bool(coastal[i]),
        )
        for i in range(n)
    )
    return RegionMap(labels, regions, tuple(frozenset(s) for s in adjacent))
