"""Regions on a planet: contiguous groups of land cells over the sphere's neighbour graph.

The same recipe as ``regions.build_regions`` (landmasses, farthest-point seeds, a terrain-weighted
multi-source Dijkstra, borders and their barriers), with the rectangle's 4-neighbour steps replaced
by the sphere's edges and centroids that are unit vectors. A ``PlanetMap`` provides the
``RegionGraph`` the simulation reads, so the engine runs on it unchanged.
"""

import hashlib
import heapq
from collections import deque
from dataclasses import dataclass

import numpy as np
from numpy.typing import NDArray

from cartulary.mapgrid import Terrain
from cartulary.planet.sphere import Sphere
from cartulary.regions import BARRIER, DEFAULT_TARGET_CELLS, MAX_REGIONS, STEP_COST, Region
from cartulary.sea import _bridge  # pyright: ignore[reportPrivateUsage]

_MIN_SEED_CANDIDATES = 2048


@dataclass(frozen=True, eq=False)
class PlanetMap:
    """Immutable partition of a planet's land into regions (a sphere's ``RegionMap``)."""

    sphere: Sphere
    cells: NDArray[np.uint8]  # terrain per cell
    labels: NDArray[np.int32]  # region id per cell; -1 for water
    regions: tuple[Region, ...]  # index == region id
    neighbors: tuple[frozenset[int], ...]
    barriers: dict[tuple[int, int], float]

    def __post_init__(self) -> None:
        for name in ("cells", "labels"):  # (frozen copies: the caller's arrays stay writable)
            frozen = getattr(self, name).copy()
            frozen.flags.writeable = False
            object.__setattr__(self, name, frozen)

    def fingerprint(self) -> str:
        """Short hash of this exact layout (which cell belongs to which id, on which sphere)."""
        digest = hashlib.sha256(f"sphere:{self.sphere.frequency}:".encode())
        digest.update(self.labels.astype("<i4").tobytes())
        return digest.hexdigest()[:16]

    def region_of_cell(self, cell: int) -> Region | None:
        label = int(self.labels[cell])
        return None if label < 0 else self.regions[label]

    def neighbors_of(self, region_id: int) -> frozenset[int]:
        return self.neighbors[region_id]

    def barrier(self, a: int, b: int) -> float:
        return self.barriers.get((min(a, b), max(a, b)), 0.0)

    def road(self, a: int, b: int) -> float:
        """A planet has no roads yet (always 0)."""
        del a, b
        return 0.0

    def regions_on_landmass(self, landmass: int) -> tuple[Region, ...]:
        return tuple(r for r in self.regions if r.landmass == landmass)

    def sea_gaps(
        self, max_distance: float, bridge_distance: float = 0.0
    ) -> dict[tuple[int, int], int]:
        """Boat distance (cells) of every sea link, keyed ``(low, high)``."""
        return planet_sea_gaps(self, max_distance, bridge_distance)


def _landmasses(sphere: Sphere, land: NDArray[np.bool_]) -> NDArray[np.int32]:
    """Landmass number per cell (-1 for water), numbered by lowest cell id."""
    landmass = np.full(sphere.count, -1, dtype=np.int32)
    count = 0
    for start in np.flatnonzero(land).tolist():
        if landmass[start] >= 0:
            continue
        landmass[start] = count
        stack = [start]
        while stack:
            cell = stack.pop()
            for n in sphere.neighbors[cell]:
                if land[n] and landmass[n] < 0:
                    landmass[n] = count
                    stack.append(n)
        count += 1
    return landmass


def _spread_seeds(points: NDArray[np.float64], k: int, rng: np.random.Generator) -> list[int]:
    """``k`` well-spread indices into ``points`` (farthest-point sampling from a random start)."""
    n = len(points)
    cap = max(_MIN_SEED_CANDIDATES, 4 * k)
    candidates = np.arange(n) if n <= cap else np.sort(rng.choice(n, size=cap, replace=False))
    sample = points[candidates]
    chosen = [int(rng.integers(len(candidates)))]
    # (squared chord lengths, summed in a fixed three-term order: a matrix product's rounding can
    # differ between machines, and this lattice is full of exact ties that ``argmax`` would flip on)
    nearest = ((sample - sample[chosen[0]]) ** 2).sum(axis=1)
    while len(chosen) < k:
        idx = int(nearest.argmax())  # first maximal => deterministic
        chosen.append(idx)
        nearest = np.minimum(nearest, ((sample - sample[idx]) ** 2).sum(axis=1))
    return [int(candidates[i]) for i in chosen]


def build_planet_regions(
    sphere: Sphere,
    cells: NDArray[np.uint8],
    *,
    seed: int,
    target_cells_per_region: int = DEFAULT_TARGET_CELLS,
) -> PlanetMap:
    """Divide the land of a planet into regions of about ``target_cells_per_region`` cells."""
    if target_cells_per_region < 1:
        msg = "target_cells_per_region must be at least 1"
        raise ValueError(msg)
    land = cells != Terrain.WATER
    landmass_of = _landmasses(sphere, land)
    rng = np.random.default_rng([seed, 0x706C616E, sphere.frequency])
    cost = [STEP_COST[Terrain(t)] for t in range(len(Terrain))]
    labels = np.full(sphere.count, -1, dtype=np.int32)
    region_landmass: list[int] = []
    for number in range(int(landmass_of.max()) + 1 if land.any() else 0):
        members = np.flatnonzero(landmass_of == number)
        k = max(1, round(len(members) / target_cells_per_region))
        first = len(region_landmass)
        if first + k > MAX_REGIONS:
            msg = f"the map would need more than {MAX_REGIONS} regions; raise the target size"
            raise ValueError(msg)
        seeds = [int(members[i]) for i in _spread_seeds(sphere.points[members], k, rng)]
        heap = [(0.0, i, cell) for i, cell in enumerate(seeds)]
        heapq.heapify(heap)
        while heap:
            dist, owner, cell = heapq.heappop(heap)
            if labels[cell] >= 0:
                continue
            labels[cell] = first + owner
            for n in sphere.neighbors[cell]:
                if landmass_of[n] == number and labels[n] < 0:
                    heapq.heappush(heap, (dist + cost[int(cells[n])], owner, n))
        region_landmass.extend([number] * k)
    return _assemble(sphere, cells, labels, region_landmass)


def _edges(sphere: Sphere) -> tuple[NDArray[np.intp], NDArray[np.intp]]:
    pairs = [(a, b) for a, around in enumerate(sphere.neighbors) for b in around if a < b]
    arr = np.array(pairs, dtype=np.intp).reshape(-1, 2)
    return arr[:, 0], arr[:, 1]


def _assemble(
    sphere: Sphere,
    cells: NDArray[np.uint8],
    labels: NDArray[np.int32],
    region_landmass: list[int],
) -> PlanetMap:
    n = len(region_landmass)
    land = labels >= 0
    flat = labels[land].astype(np.intp)
    counts = np.bincount(
        flat * len(Terrain) + cells[land].astype(np.intp), minlength=n * len(Terrain)
    ).reshape(n, len(Terrain))
    sizes = counts.sum(axis=1)
    centre = np.zeros((n, 3))
    for axis in range(3):
        centre[:, axis] = np.bincount(flat, weights=sphere.points[land, axis], minlength=n)
    norm = np.linalg.norm(centre, axis=1)
    centre = centre / np.where(norm > 0, norm, 1.0)[:, None]  # (a region on the whole sphere: 0)

    a, b = _edges(sphere)
    la, lb = labels[a], labels[b]
    water_edge = (la < 0) != (lb < 0)  # a land cell beside a water cell
    coastal_cells = np.where(la[water_edge] >= 0, la[water_edge], lb[water_edge])
    coastal = np.bincount(coastal_cells, minlength=n) > 0

    border = (la != lb) & (la >= 0) & (lb >= 0)
    lo = np.minimum(la[border], lb[border]).astype(np.int64)
    hi = np.maximum(la[border], lb[border]).astype(np.int64)
    table = np.array([BARRIER[Terrain(t)] for t in range(len(Terrain))])
    hardness = np.maximum(table[cells[a[border]]], table[cells[b[border]]])
    keys = lo * n + hi
    barriers: dict[tuple[int, int], float] = {}
    adjacent: list[set[int]] = [set() for _ in range(n)]
    if keys.size:
        unique, inverse = np.unique(keys, return_inverse=True)
        total = np.bincount(inverse, weights=hardness)
        count = np.bincount(inverse)
        for k, t, c in zip(unique.tolist(), total.tolist(), count.tolist(), strict=True):
            x, y = k // n, k % n
            adjacent[x] |= {y}
            adjacent[y] |= {x}
            barriers[(x, y)] = round(t / c, 4)

    regions = tuple(
        Region(
            id=i,
            landmass=region_landmass[i],
            cell_count=int(sizes[i]),
            centroid=(float(centre[i, 0]), float(centre[i, 1]), float(centre[i, 2])),
            terrain_counts=tuple(int(c) for c in counts[i]),
            coastal=bool(coastal[i]),
        )
        for i in range(n)
    )
    return PlanetMap(
        sphere, cells, labels, regions, tuple(frozenset(s) for s in adjacent), barriers
    )


def planet_sea_gaps(
    planet: PlanetMap, max_distance: float, bridge_distance: float = 0.0
) -> dict[tuple[int, int], int]:
    """Boat distances between regions across water: ``sea.compute_sea_gaps`` on the sphere's graph.

    Distance counts cells along the shortest water route (a strait one water cell wide is 2). All
    water is navigable, lakes included.
    """
    count = len(planet.regions)
    if count == 0 or max_distance < 2:
        return {}
    sphere, labels = planet.sphere, planet.labels
    landmass = np.array([r.landmass for r in planet.regions], dtype=np.intp)
    reach = max_distance + max(0.0, bridge_distance)
    limit = int(reach)

    owner = np.full(sphere.count, -1, dtype=np.int32)
    dist = np.zeros(sphere.count, dtype=np.int32)
    touching: dict[int, set[int]] = {}
    queue: deque[int] = deque()
    for cell in np.flatnonzero(labels >= 0).tolist():
        for n in sphere.neighbors[cell]:
            if labels[n] < 0:
                touching.setdefault(n, set()).add(int(labels[cell]))
                if owner[n] < 0:
                    owner[n] = labels[cell]
                    dist[n] = 1
                    queue.append(n)
    while queue:
        cell = queue.popleft()
        if dist[cell] >= limit:
            continue
        for n in sphere.neighbors[cell]:
            if labels[n] < 0 and owner[n] < 0:
                owner[n] = owner[cell]
                dist[n] = dist[cell] + 1
                queue.append(n)

    region = np.where(labels >= 0, labels, owner)
    steps = np.where(labels >= 0, 0, dist)
    a, b = _edges(sphere)
    wet = ~((labels[a] >= 0) & (labels[b] >= 0)) & (region[a] >= 0) & (region[b] >= 0)
    gaps: dict[tuple[int, int], int] = {}
    wide: dict[tuple[int, int], int] = {}
    for ra, rb, da, db in zip(
        region[a[wet]].tolist(),
        region[b[wet]].tolist(),
        steps[a[wet]].tolist(),
        steps[b[wet]].tolist(),
        strict=True,
    ):
        if ra == rb or landmass[ra] == landmass[rb]:
            continue
        key = (ra, rb) if ra < rb else (rb, ra)
        total = da + db + 1
        if total <= max_distance:
            gaps[key] = min(gaps.get(key, total), total)
        elif total <= reach:
            wide[key] = min(wide.get(key, total), total)
    for touched in touching.values():  # a strait one water cell wide: distance 2
        ordered = sorted(touched)
        for i, x in enumerate(ordered):
            for y in ordered[i + 1 :]:
                if landmass[x] != landmass[y]:
                    gaps[(x, y)] = 2
    if wide:
        _bridge(gaps, wide, landmass)
    return gaps
