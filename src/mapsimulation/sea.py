"""Sea links: which coastal regions on *different* landmasses can reach each other by boat.

Coordinates follow ``regions``: cells are ``(x, y)``, arrays are indexed ``[y, x]``; water is
label ``-1`` in ``RegionMap.labels``. Distances are in map cells, moving in 4 directions.

Method: a breadth-first flood from every coastal land cell claims each water cell for the
nearest coastal region (ties go to whichever the row-major scan reached first, so the result
is deterministic). Wherever two claims meet, or a claim touches foreign land, the two regions
are linked if the shortest boat route through that spot is at most ``max_distance`` cells.
This links *neighbouring* coasts (the nearest on each side), not every pair within range.
"""

from collections import deque
from collections.abc import Iterator

import numpy as np
from numpy.typing import NDArray

from mapsimulation.regions import RegionMap

_STEPS = ((1, 0), (-1, 0), (0, 1), (0, -1))


def compute_sea_links(regions: RegionMap, max_distance: float) -> tuple[frozenset[int], ...]:
    """Sea-linked regions for every region id (symmetric; empty if ``max_distance < 2``)."""
    count = len(regions.regions)
    empty: tuple[frozenset[int], ...] = tuple(frozenset() for _ in range(count))
    if count == 0 or max_distance < 2:
        return empty
    labels = regions.labels
    landmass = np.array([r.landmass for r in regions.regions], dtype=np.intp)
    owner, dist = _flood(labels, int(max_distance))
    pairs: set[tuple[int, int]] = set()

    for a, b, da, db in _neighbour_pairs(labels, owner, dist):
        if a < 0 or b < 0 or a == b or landmass[a] == landmass[b]:
            continue
        if da + db + 1 <= max_distance:
            pairs.add((a, b) if a < b else (b, a))

    links: list[set[int]] = [set() for _ in range(count)]
    for a, b in pairs:
        links[a].add(b)
        links[b].add(a)
    return tuple(frozenset(s) for s in links)


def _flood(labels: NDArray[np.int32], limit: int) -> tuple[NDArray[np.int32], NDArray[np.int32]]:
    """Nearest coastal region (``owner``) and boat distance to it (``dist``) per water cell."""
    height, width = labels.shape
    grid = labels.tolist()
    owner = [[-1] * width for _ in range(height)]
    dist = [[0] * width for _ in range(height)]
    queue: deque[tuple[int, int]] = deque()
    for y in range(height):
        for x in range(width):
            region = grid[y][x]
            if region < 0:
                continue
            for dx, dy in _STEPS:
                nx, ny = x + dx, y + dy
                if 0 <= nx < width and 0 <= ny < height and grid[ny][nx] < 0 and owner[ny][nx] < 0:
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
    return np.array(owner, dtype=np.int32), np.array(dist, dtype=np.int32)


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
