"""Sea links: which coastal regions on *different* landmasses can reach each other by boat.

Coordinates follow ``regions``: cells are ``(x, y)``, arrays are indexed ``[y, x]``; water is
label ``-1`` in ``RegionMap.labels``. Distances are in map cells, moving in 4 directions.

Method: a breadth-first flood from every coastal land cell claims each water cell for the
nearest coastal region (ties go to whichever the row-major scan reached first, so the result
is deterministic). Wherever two claims meet, or a claim touches foreign land, the two regions
are linked if the shortest boat route through that spot is at most ``max_distance`` cells.
This links *neighbouring* coasts (the nearest on each side), not every pair within range, so
raising the range beyond the widest gap you want crossed changes little. Any two regions of
different landmasses that touch the same water cell (a one-cell strait) are always linked, even
if another coast claimed that cell first.

Bridges: with ``bridge_distance`` > 0, groups of landmasses that no in-range link joins are
connected anyway by the shortest crossing between them (up to ``max_distance + bridge_distance``
cells), a minimum spanning forest over the landmass groups, so a wide ocean does not leave an
island out of reach for ever. Links within ``max_distance`` are the same with or without it.

All water counts as navigable, including inland lakes: a lake with an island in it is a boat
route between the island and the shore.
"""

from collections import deque
from collections.abc import Iterator

import numpy as np
from numpy.typing import NDArray

from mapsimulation.regions import RegionMap

_STEPS = ((1, 0), (-1, 0), (0, 1), (0, -1))


def compute_sea_gaps(
    regions: RegionMap, max_distance: float, bridge_distance: float = 0.0
) -> dict[tuple[int, int], int]:
    """The boat distance (cells) of every sea link, keyed by the region pair ``(low, high)``.

    The shortest route found for the pair; a one-cell strait is 2. Empty if ``max_distance < 2``.
    With ``bridge_distance`` > 0 the shortest crossings that join otherwise separate groups of
    landmasses are added too, up to ``max_distance + bridge_distance`` cells.
    """
    count = len(regions.regions)
    if count == 0 or max_distance < 2:
        return {}
    labels = regions.labels
    landmass = np.array([r.landmass for r in regions.regions], dtype=np.intp)
    reach = max_distance + max(0.0, bridge_distance)
    owner, dist, shared = _flood(labels, int(reach))
    gaps: dict[tuple[int, int], int] = {}
    wide: dict[tuple[int, int], int] = {}  # crossings beyond ``max_distance``, bridge candidates

    for a, b, da, db in _neighbour_pairs(labels, owner, dist):
        if a < 0 or b < 0 or a == b or landmass[a] == landmass[b]:
            continue
        key = (a, b) if a < b else (b, a)
        total = da + db + 1
        if total <= max_distance:
            gaps[key] = min(gaps.get(key, total), total)
        elif total <= reach:
            wide[key] = min(wide.get(key, total), total)

    for regions_at_cell in shared.values():  # a strait one water cell wide: distance 2
        ordered = sorted(regions_at_cell)
        for i, a in enumerate(ordered):
            for b in ordered[i + 1 :]:
                if landmass[a] != landmass[b]:
                    gaps[(a, b)] = 2
    if wide:
        _bridge(gaps, wide, landmass)
    return gaps


def _bridge(
    gaps: dict[tuple[int, int], int],
    wide: dict[tuple[int, int], int],
    landmass: NDArray[np.intp],
) -> None:
    """Add the shortest ``wide`` crossings that join landmass groups the ``gaps`` leave apart."""
    parent: dict[int, int] = {}

    def find(x: int) -> int:
        parent.setdefault(x, x)
        while parent[x] != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x

    for a, b in gaps:
        parent[find(int(landmass[a]))] = find(int(landmass[b]))
    for (a, b), gap in sorted(wide.items(), key=lambda item: (item[1], item[0])):
        root_a, root_b = find(int(landmass[a])), find(int(landmass[b]))
        if root_a != root_b:
            parent[root_a] = root_b
            gaps[(a, b)] = gap


def links_from_gaps(count: int, gaps: dict[tuple[int, int], int]) -> tuple[frozenset[int], ...]:
    """Sea-linked regions for every region id (symmetric), from the gaps of ``compute_sea_gaps``."""
    links: list[set[int]] = [set() for _ in range(count)]
    for a, b in gaps:
        links[a].add(b)
        links[b].add(a)
    return tuple(frozenset(s) for s in links)


def compute_sea_links(regions: RegionMap, max_distance: float) -> tuple[frozenset[int], ...]:
    """Sea-linked regions for every region id (symmetric; empty if ``max_distance < 2``)."""
    return links_from_gaps(len(regions.regions), compute_sea_gaps(regions, max_distance))


def _flood(
    labels: NDArray[np.int32], limit: int
) -> tuple[NDArray[np.int32], NDArray[np.int32], dict[tuple[int, int], set[int]]]:
    """Nearest coastal region (``owner``) and boat distance to it (``dist``) per water cell.

    Also returns, for every water cell, the set of land regions directly touching it.
    """
    height, width = labels.shape
    grid = labels.tolist()
    owner = [[-1] * width for _ in range(height)]
    dist = [[0] * width for _ in range(height)]
    queue: deque[tuple[int, int]] = deque()
    touching: dict[tuple[int, int], set[int]] = {}
    for y in range(height):
        for x in range(width):
            region = grid[y][x]
            if region < 0:
                continue
            for dx, dy in _STEPS:
                nx, ny = x + dx, y + dy
                if 0 <= nx < width and 0 <= ny < height and grid[ny][nx] < 0:
                    touching.setdefault((nx, ny), set()).add(region)
                    if owner[ny][nx] < 0:
                        owner[ny][nx] = region
                        dist[ny][nx] = 1
                        queue.append((nx, ny))
    while queue:
        x, y = queue.popleft()
        if dist[y][x] >= limit:
            continue
        for dx, dy in _STEPS:
            nx, ny = x + dx, y + dy
            if 0 <= nx < width and 0 <= ny < height and grid[ny][nx] < 0 and owner[ny][nx] < 0:
                owner[ny][nx] = owner[y][x]
                dist[ny][nx] = dist[y][x] + 1
                queue.append((nx, ny))
    shared = {cell: regions for cell, regions in touching.items() if len(regions) > 1}
    return np.array(owner, dtype=np.int32), np.array(dist, dtype=np.int32), shared


def _neighbour_pairs(
    labels: NDArray[np.int32], owner: NDArray[np.int32], dist: NDArray[np.int32]
) -> Iterator[tuple[int, int, int, int]]:
    """Each 4-adjacent cell pair as (region a, region b, boat distance a, boat distance b).

    A water cell's region is its flood owner and its distance the flood distance; a land cell's
    region is its own label and its distance 0. Land-land and unclaimed pairs are skipped.
    """
    region = np.where(labels >= 0, labels, owner)
    steps = np.where(labels >= 0, 0, dist)
    claimed = region >= 0
    for sl_a, sl_b in (
        ((slice(None), slice(None, -1)), (slice(None), slice(1, None))),
        ((slice(None, -1), slice(None)), (slice(1, None), slice(None))),
    ):
        both = claimed[sl_a] & claimed[sl_b] & ~((labels[sl_a] >= 0) & (labels[sl_b] >= 0))
        ys, xs = np.nonzero(both)
        ra, rb = region[sl_a][ys, xs], region[sl_b][ys, xs]
        da, db = steps[sl_a][ys, xs], steps[sl_b][ys, xs]
        pairs: list[tuple[int, int, int, int]] = list(
            zip(ra.tolist(), rb.tolist(), da.tolist(), db.tolist(), strict=True)
        )
        yield from pairs
