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

Border strength: every pair of neighbouring regions has a *barrier* from 0 (open) to 1 (a wall),
worked out from the terrain on the two sides of their shared border (``BARRIER``): a mountain
ridge is hard to cross, plains are not. It is derived data and never changes which cell belongs
to which region, so it is not part of the fingerprint.

Layouts: ``layout=1`` ("classic", the only one before layouts existed) is what every saved project
uses and is never changed. ``layout=2`` ("natural") spaces seeds over passable land, makes
ridges and river banks costly to grow across so borders settle on them, and lets regions face
each other across a single-cell river (a crossing with its own barrier) instead of not being
neighbours at all. ``layout=3`` is the same drawing, but only a real river counts as a crossing
(a long, thin line of water, see ``_river_cells``): not a short inlet, a pool, or the narrow mouth
of a bay, which layout 2 also joined.
"""

from __future__ import annotations

import hashlib
import heapq
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Protocol

import numpy as np

from cartulary.mapgrid import Terrain, TerrainGrid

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

LAYOUT_CLASSIC = 1
LAYOUT_NATURAL = 2
LAYOUT_RIVERS = 3  # natural, with crossings only over real rivers
LAYOUTS = (LAYOUT_CLASSIC, LAYOUT_NATURAL, LAYOUT_RIVERS)
MIN_RIVER_CELLS = 6  # a thin line of water this long is a river; shorter is an inlet or a pool

# The natural layout floods like a watershed: a region grows through everything it can reach
# before crossing a ridge or a river bank, and the highest such obstacle crossed so far (the
# "level") orders growth, with distance breaking ties. Two valleys' floods therefore meet on
# the ridge between them. Banks cost nothing today (a river is joined by ``_river_crossings``
# instead); giving ``LEVEL_BANK`` a value would change the layout, so it needs a new layout number.
LEVEL_OPEN = 0.0
LEVEL_BANK = 0.0  # a cell beside water (a river bank or a coast)
LEVEL_RIDGE = 1.0  # mountains and snow
_RIDGE_TERRAIN = (Terrain.MOUNTAIN, Terrain.SNOW)

# How hard a border is to cross, by the terrain of the cells either side of it (0 open, 1 a wall).
BARRIER: dict[Terrain, float] = {
    Terrain.WATER: 0.0,
    Terrain.PLAINS: 0.0,
    Terrain.FOREST: 0.15,
    Terrain.DESERT: 0.35,
    Terrain.SNOW: 0.8,
    Terrain.MOUNTAIN: 1.0,
}
RIVER_BARRIER = 0.6  # regions that face each other only across a river or strait on one landmass

_MIN_SEED_CANDIDATES = 2048
_NEIGHBORS = ((1, 0), (-1, 0), (0, 1), (0, -1))


@dataclass(frozen=True)
class Region:
    id: int
    landmass: int
    cell_count: int
    # (x, y) in cell units on a flat map; a unit vector (x, y, z) on a planet (``cartulary.planet``)
    centroid: tuple[float, ...]
    terrain_counts: tuple[int, ...]  # indexed by Terrain value
    coastal: bool

    def count(self, terrain: Terrain) -> int:
        return self.terrain_counts[terrain]

    @property
    def dominant_terrain(self) -> Terrain:
        """Most common terrain; ties resolve to the lowest terrain value."""
        counts = np.array(self.terrain_counts)
        return Terrain(int(counts.argmax()))


def centroid_distance_sq(a: tuple[float, ...], b: tuple[float, ...]) -> float:
    """Squared distance between two centroids: Euclidean in cell units on a flat map, the squared
    chord between two unit vectors on a planet (monotonic in the great-circle distance, so
    orderings agree). Written as a plain sum so a flat map's numbers are what they always were."""
    return sum((p - q) ** 2 for p, q in zip(a, b, strict=True))


class RegionGraph(Protocol):
    """What the simulation reads of a map: regions, who borders whom, and how far apart they are.

    ``RegionMap`` (a flat grid) and ``cartulary.planet.PlanetMap`` (a sphere) both provide it, so
    the engine never needs to know which geometry it runs on.
    """

    @property
    def regions(self) -> tuple[Region, ...]: ...

    @property
    def neighbors(self) -> tuple[frozenset[int], ...]: ...

    def neighbors_of(self, region_id: int) -> frozenset[int]: ...

    def barrier(self, a: int, b: int) -> float: ...

    def road(self, a: int, b: int) -> float:
        """How well a road joins neighbouring regions ``a`` and ``b``: 0 (none) to 1."""
        ...

    def regions_on_landmass(self, landmass: int) -> tuple[Region, ...]: ...

    def sea_gaps(
        self, max_distance: float, bridge_distance: float = 0.0
    ) -> dict[tuple[int, int], int]:
        """Boat distance of every sea link, keyed by the region pair ``(low, high)``."""
        ...


@dataclass(frozen=True, eq=False)
class RegionMap:
    """Immutable partition of a grid's land into regions."""

    labels: NDArray[np.int32]  # region id per cell; -1 for water
    regions: tuple[Region, ...]  # index == region id
    neighbors: tuple[frozenset[int], ...]  # land-adjacent region ids, index == region id
    # how hard each neighbouring pair's border is to cross: (low id, high id) -> 0 open .. 1 a wall
    barriers: dict[tuple[int, int], float] = field(default_factory=lambda: {})
    # the pairs of regions a road joins, (low id, high id) -> strength: an overlay (``roads``) that
    # never changes the layout, so it is left out of ``fingerprint()``
    roads: dict[tuple[int, int], float] = field(default_factory=lambda: {})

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

    def barrier(self, a: int, b: int) -> float:
        """How hard the border between neighbouring regions ``a`` and ``b`` is to cross (0 to 1)."""
        return self.barriers.get((min(a, b), max(a, b)), 0.0)

    def road(self, a: int, b: int) -> float:
        """How well a road joins regions ``a`` and ``b`` (0 when none does)."""
        return self.roads.get((min(a, b), max(a, b)), 0.0)

    def sea_gaps(
        self, max_distance: float, bridge_distance: float = 0.0
    ) -> dict[tuple[int, int], int]:
        from cartulary.sea import compute_sea_gaps  # (sea imports this module)

        return compute_sea_gaps(self, max_distance, bridge_distance)

    def regions_on_landmass(self, landmass: int) -> tuple[Region, ...]:
        return tuple(r for r in self.regions if r.landmass == landmass)


def build_regions(
    grid: TerrainGrid,
    *,
    seed: int,
    target_cells_per_region: int = DEFAULT_TARGET_CELLS,
    layout: int = LAYOUT_CLASSIC,
) -> RegionMap:
    """Partition ``grid``'s land into regions of roughly ``target_cells_per_region`` cells.

    ``layout`` picks how regions are drawn (see the module docstring); the classic layout is the
    default and is byte-for-byte what it always was.
    """
    if target_cells_per_region < 1:
        msg = "target_cells_per_region must be >= 1"
        raise ValueError(msg)
    if layout not in LAYOUTS:
        msg = f"layout must be one of {LAYOUTS}"
        raise ValueError(msg)
    natural = layout in (LAYOUT_NATURAL, LAYOUT_RIVERS)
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
    rough = (cells == Terrain.MOUNTAIN) | (cells == Terrain.SNOW)
    levels = _growth_levels(cells) if natural else None
    basin_of = _basins(cells, rough, target_cells_per_region) if natural else None

    start = 0
    for landmass, (k, end) in enumerate(zip(wanted, ends.tolist(), strict=True)):
        xs, ys = xs_all[start:end], ys_all[start:end]
        start = end
        if (
            basin_of is not None
        ):  # natural: seeds are shared out among the landmass's basins (see _basin_seeds)
            seeds = _basin_seeds(basin_of[ys, xs], xs, ys, k, rng)
        else:
            seeds = _spread_seeds(xs, ys, k, rng)
        first_id = len(region_landmass)
        grow_regions(cells, landmass_of, landmass, xs, ys, seeds, first_id, labels, levels=levels)
        region_landmass.extend([landmass] * k)

    return _assemble(
        cells, labels, region_landmass, crossings=natural, rivers_only=layout == LAYOUT_RIVERS
    )


def _basins(cells: NDArray[np.uint8], rough: NDArray[np.bool_], target: int) -> NDArray[np.int32]:
    """Label the stretches of land that deserve seeds of their own: -1 elsewhere.

    These are the connected passable areas, plus mountain ranges wide enough (at least
    ``target`` cells) to hold a region; a thin ridge stays -1 and is only ever a border.
    """
    flat = np.where(rough, int(Terrain.WATER), cells).astype(np.uint8)
    basins = _label_landmasses(flat)
    ridge = _label_landmasses(
        np.where(rough, int(Terrain.PLAINS), int(Terrain.WATER)).astype(np.uint8)
    )
    wide = np.bincount(ridge[ridge >= 0].ravel(), minlength=int(ridge.max()) + 2) >= target
    use = (ridge >= 0) & wide[np.maximum(ridge, 0)]
    return np.where(basins >= 0, basins, np.where(use, int(basins.max()) + 1 + ridge, -1)).astype(
        np.int32
    )


def _basin_seeds(
    basins: NDArray[np.int32],
    xs: NDArray[np.intp],
    ys: NDArray[np.intp],
    k: int,
    rng: np.random.Generator,
) -> list[int]:
    """Pick ``k`` seeds for a landmass, shared among its basins in proportion to their area.

    A basin is a connected stretch of passable land (``basins`` labels each cell, -1 on a
    ridge). Growth floods a basin before it climbs a ridge, so a basin with no seed of its own
    would be swallowed whole by a neighbour; sharing seeds by area keeps regions near the target
    size and lets their borders meet on the ridges. Ridge cells (and landmasses with too few
    passable cells for ``k`` seeds) fall back to spreading seeds over everything.
    """
    passable = np.flatnonzero(basins >= 0)
    if len(passable) < k:
        return _spread_seeds(xs, ys, k, rng)
    ids, counts = np.unique(basins[passable], return_counts=True)
    exact = counts * k / len(passable)
    quota = np.floor(exact).astype(np.intp)
    # largest remainder (ties to the lower basin id) hands out the seeds the floors left over
    for i in np.argsort(-(exact - quota), kind="stable")[: k - int(quota.sum())]:
        quota[i] += 1
    seeds: list[int] = []
    for basin, q in zip(ids.tolist(), quota.tolist(), strict=True):
        if q:
            members = np.flatnonzero(basins == basin)
            seeds.extend(int(members[i]) for i in _spread_seeds(xs[members], ys[members], q, rng))
    return seeds


def _growth_levels(cells: NDArray[np.uint8]) -> NDArray[np.float64]:
    """How much of an obstacle each cell is to a growing region (see ``LEVEL_*``)."""
    water = cells == Terrain.WATER
    near = np.zeros_like(water)
    near[1:, :] |= water[:-1, :]
    near[:-1, :] |= water[1:, :]
    near[:, 1:] |= water[:, :-1]
    near[:, :-1] |= water[:, 1:]
    levels = np.full(cells.shape, LEVEL_OPEN)
    levels[near & ~water] = LEVEL_BANK
    for terrain in _RIDGE_TERRAIN:
        levels[cells == terrain] = LEVEL_RIDGE
    return levels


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
    *,
    levels: NDArray[np.float64] | None = None,
) -> None:
    """Terrain-weighted multi-source Dijkstra; the first seed to reach a cell owns it.

    Building block for ``build_regions``: writes region ids ``first_id + i`` into
    ``labels`` in place for the cells of ``landmass``. ``seeds`` index into ``xs``/``ys``,
    which must list exactly that landmass's cells; inputs are trusted, not validated.

    Growth is cell-by-cell through land, so every region is 4-connected by construction.
    With ``levels`` (the natural layout) growth is ordered by the highest level crossed so far and
    then by distance, instead of by distance alone: a watershed, so borders settle on ridges.
    """
    height, width = cells.shape
    cost = [STEP_COST[Terrain(t)] for t in range(len(Terrain))]
    heap = [(0.0, 0.0, i, int(xs[s]), int(ys[s])) for i, s in enumerate(seeds)]
    heapq.heapify(heap)
    while heap:
        level, dist, owner, x, y = heapq.heappop(heap)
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
                step = cost[int(cells[ny, nx])]
                crossed = level if levels is None else max(level, float(levels[ny, nx]))
                heapq.heappush(heap, (crossed, dist + step, owner, nx, ny))


def _assemble(
    cells: NDArray[np.uint8],
    labels: NDArray[np.int32],
    region_landmass: list[int],
    *,
    crossings: bool = False,
    rivers_only: bool = False,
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

    barriers = _border_strengths(cells, labels, n)
    if crossings:  # regions facing each other across one water cell of the same landmass
        for u, v in _river_crossings(cells, labels, region_landmass, rivers_only=rivers_only):
            if v not in adjacent[u]:
                adjacent[u].add(v)
                adjacent[v].add(u)
                barriers[(u, v)] = RIVER_BARRIER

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
    return RegionMap(labels, regions, tuple(frozenset(s) for s in adjacent), barriers)


def _border_strengths(
    cells: NDArray[np.uint8], labels: NDArray[np.int32], n: int
) -> dict[tuple[int, int], float]:
    """Crossing difficulty of each shared border: for every touching cell pair the harder of the two
    cells (see ``BARRIER``), averaged along the border. Keys are (low id, high id)."""
    table = np.array([BARRIER[Terrain(t)] for t in range(len(Terrain))])
    keys: list[NDArray[np.int64]] = []
    costs: list[NDArray[np.float64]] = []
    for a, b, ca, cb in (
        (labels[:, :-1], labels[:, 1:], cells[:, :-1], cells[:, 1:]),
        (labels[:-1, :], labels[1:, :], cells[:-1, :], cells[1:, :]),
    ):
        mask = (a != b) & (a >= 0) & (b >= 0)
        lo = np.minimum(a[mask], b[mask]).astype(np.int64)
        hi = np.maximum(a[mask], b[mask]).astype(np.int64)
        keys.append(lo * n + hi)
        costs.append(np.maximum(table[ca[mask]], table[cb[mask]]))  # the harder side decides
    key = np.concatenate(keys)
    if key.size == 0:
        return {}
    cost = np.concatenate(costs)
    unique, inverse = np.unique(key, return_inverse=True)
    total = np.bincount(inverse, weights=cost)
    count = np.bincount(inverse)
    return {
        (int(k) // n, int(k) % n): round(float(t) / int(c), 4)
        for k, t, c in zip(unique.tolist(), total.tolist(), count.tolist(), strict=True)
    }


def _river_cells(cells: NDArray[np.uint8]) -> NDArray[np.bool_]:
    """Water cells that belong to a river: a thin line of at least ``MIN_RIVER_CELLS`` cells.

    A water cell is *wide* if some all-water 3x3 block covers it (open sea, lakes, bays) and
    *thin* otherwise. Thin cells that touch (4-neighbours) form a line; one at least
    ``MIN_RIVER_CELLS`` long is a river. A short inlet, a one-cell pool or the narrow mouth of a
    bay are too short to count. Deterministic: components are found in row-major order.
    """
    water = cells == Terrain.WATER
    height, width = water.shape
    # (beyond the map's edge counts as water, so a sea along the edge is wide, not a river)
    padded = np.pad(water, 1, constant_values=True)
    full = water.copy()
    for dy in (-1, 0, 1):
        for dx in (-1, 0, 1):
            full &= padded[1 + dy : 1 + dy + height, 1 + dx : 1 + dx + width]
    wide = full.copy()
    wide[1:, :] |= full[:-1, :]
    wide[:-1, :] |= full[1:, :]
    wide[:, 1:] |= wide[:, :-1].copy()
    wide[:, :-1] |= wide[:, 1:].copy()
    thin = water & ~wide
    rivers = np.zeros_like(water)
    seen = np.zeros_like(water)
    for y0, x0 in np.argwhere(thin).tolist():
        if seen[y0, x0]:
            continue
        seen[y0, x0] = True
        line = [(y0, x0)]
        stack = [(y0, x0)]
        while stack:
            y, x = stack.pop()
            for dx, dy in _NEIGHBORS:
                ny, nx = y + dy, x + dx
                if 0 <= ny < height and 0 <= nx < width and thin[ny, nx] and not seen[ny, nx]:
                    seen[ny, nx] = True
                    line.append((ny, nx))
                    stack.append((ny, nx))
        if len(line) >= MIN_RIVER_CELLS:
            for y, x in line:
                rivers[y, x] = True
    return rivers


def _river_crossings(
    cells: NDArray[np.uint8],
    labels: NDArray[np.int32],
    region_landmass: list[int],
    *,
    rivers_only: bool = False,
) -> set[tuple[int, int]]:
    """Pairs of regions of one landmass split by exactly one water cell (a river or a strait).

    With ``rivers_only`` the cell must be part of a river (``_river_cells``).
    """
    water = _river_cells(cells) if rivers_only else cells == Terrain.WATER
    found: set[tuple[int, int]] = set()
    for a, mid, b in (
        (labels[:, :-2], water[:, 1:-1], labels[:, 2:]),
        (labels[:-2, :], water[1:-1, :], labels[2:, :]),
    ):
        mask = mid & (a >= 0) & (b >= 0) & (a != b)
        if not mask.any():
            continue
        lo = np.minimum(a[mask], b[mask])
        hi = np.maximum(a[mask], b[mask])
        for u, v in np.unique(np.stack([lo, hi], axis=1), axis=0).tolist():
            if region_landmass[u] == region_landmass[v]:
                found.add((u, v))
    return found
