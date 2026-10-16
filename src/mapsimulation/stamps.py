"""Shaped terrain stamps: a feature (mountain range, lake, river...) laid over an existing map.

Coordinate convention (same as ``mapgrid``): ``(x, y)`` with ``x`` the column (left to right)
and ``y`` the row (top to bottom), origin top-left; numpy arrays are indexed ``[y, x]``.

``stamp_cells`` is a pure, deterministic function of ``(grid, kind, points, size, seed)``. It
returns only the cells that would change; the caller decides whether to keep them (the browser
adds them to its pending paint and saves them as ordinary terrain corrections).
"""

from __future__ import annotations

import itertools
from enum import StrEnum
from typing import TYPE_CHECKING

import numpy as np

from mapsimulation.mapgen import fbm
from mapsimulation.mapgrid import Terrain

if TYPE_CHECKING:
    from collections.abc import Sequence

    from numpy.typing import NDArray

    from mapsimulation.mapgrid import TerrainGrid

MAX_POINTS = 200
MIN_SIZE = 1
MAX_SIZE = 40
MAX_STAMP_CELLS = 20_000
MAX_PATH_CELLS = 2_000  # rasterised drag length; bounds the work below
_SEED_SALT = 0x7374616D  # "stam"


class StampKind(StrEnum):
    MOUNTAINS = "mountains"
    LAKE = "lake"
    RIVER = "river"
    FOREST = "forest"
    DESERT = "desert"
    ISLAND = "island"


class StampError(ValueError):
    """The stamp request is invalid or would change too many cells."""


def _line(a: tuple[int, int], b: tuple[int, int]) -> list[tuple[int, int]]:
    """4-connected cells from ``a`` to ``b`` inclusive (so a rasterised river has no gaps)."""
    (x, y), (x1, y1) = a, b
    cells = [(x, y)]
    while (x, y) != (x1, y1):
        if abs(x1 - x) >= abs(y1 - y):
            x += 1 if x1 > x else -1
        else:
            y += 1 if y1 > y else -1
        cells.append((x, y))
    return cells


def _path(points: Sequence[tuple[int, int]]) -> list[tuple[int, int]]:
    cells: list[tuple[int, int]] = [points[0]]
    for a, b in itertools.pairwise(points):
        cells.extend(_line(a, b)[1:])
    return cells


def _meander(
    path: list[tuple[int, int]], size: int, grid: TerrainGrid, rng: np.random.Generator
) -> list[tuple[int, int]]:
    """Wander a dragged river sideways (a bounded random walk) and reconnect it gap-free."""
    amplitude = min(6, 2 + size // 6)
    steps = rng.integers(-1, 2, size=len(path))
    walk = np.clip(np.cumsum(steps), -amplitude, amplitude)
    # taper to nothing at both ends so the river still starts and ends where it was dragged
    ramp = max(1, len(path) // 4)
    index = np.arange(len(path))
    taper = np.minimum(1.0, np.minimum(index, len(path) - 1 - index) / ramp)
    offsets = np.rint(walk * taper).astype(int).tolist()
    mostly_vertical = abs(path[-1][1] - path[0][1]) >= abs(path[-1][0] - path[0][0])
    moved: list[tuple[int, int]] = []
    for (x, y), off in zip(path, offsets, strict=True):
        nx, ny = (x + off, y) if mostly_vertical else (x, y + off)
        moved.append((min(max(nx, 0), grid.width - 1), min(max(ny, 0), grid.height - 1)))
    return _path(moved)


def _distance_to_path(
    path: list[tuple[int, int]], x0: int, y0: int, width: int, height: int, reach: float
) -> NDArray[np.float64]:
    """Distance to the path for cells of a ``width`` x ``height`` box at ``(x0, y0)``.

    Only cells within ``reach`` of some path cell get a finite value (every stamp shape stays
    inside that radius), so the work is ``len(path)`` small windows rather than whole boxes.
    """
    best = np.full((height, width), np.inf)
    radius = int(np.ceil(reach))
    for px, py in path:
        lx, ly = px - x0, py - y0
        xa, xb = max(0, lx - radius), min(width, lx + radius + 1)
        ya, yb = max(0, ly - radius), min(height, ly + radius + 1)
        yy, xx = np.mgrid[ya:yb, xa:xb]
        window = best[ya:yb, xa:xb]
        np.minimum(window, np.hypot(xx - lx, yy - ly), out=window)
    return best


def stamp_cells(
    grid: TerrainGrid,
    kind: StampKind,
    points: Sequence[tuple[int, int]],
    size: int,
    seed: int,
) -> dict[tuple[int, int], Terrain]:
    """Cells of ``grid`` that ``kind`` changes when dragged along ``points``.

    ``size`` is the radius in cells (a river's width grows slowly with it). One point is a
    click; several points are a drag path. Raises ``StampError`` for bad input or a stamp over
    ``MAX_STAMP_CELLS`` cells.
    """
    try:
        kind = StampKind(kind)
    except ValueError:
        msg = "unknown stamp kind"
        raise StampError(msg) from None
    if not points or len(points) > MAX_POINTS:
        msg = f"a stamp needs between 1 and {MAX_POINTS} points"
        raise StampError(msg)
    if not MIN_SIZE <= size <= MAX_SIZE:
        msg = f"size must be between {MIN_SIZE} and {MAX_SIZE}"
        raise StampError(msg)
    if any(not grid.in_bounds(x, y) for x, y in points):
        msg = "every point must be inside the map"
        raise StampError(msg)

    path = _path(points)
    if len(path) > MAX_PATH_CELLS:
        msg = "that drag is too long for one feature; place it in several pieces"
        raise StampError(msg)
    if kind is StampKind.RIVER and len(path) > 2:
        path = _meander(path, size, grid, np.random.default_rng([seed, _SEED_SALT, 99, len(path)]))
    reach = size if kind is not StampKind.RIVER else 1 + size // 10
    margin = reach + 2
    x0 = max(0, min(x for x, _ in path) - margin)
    y0 = max(0, min(y for _, y in path) - margin)
    x1 = min(grid.width, max(x for x, _ in path) + margin + 1)
    y1 = min(grid.height, max(y for _, y in path) + margin + 1)
    width, height = x1 - x0, y1 - y0
    rng = np.random.default_rng(
        [seed, _SEED_SALT, list(StampKind).index(kind), x0, y0, width, height]
    )
    noise = fbm(rng, height, width, max(2, min(width, height) // 6), octaves=3)
    dist = _distance_to_path(path, x0, y0, width, height, 1.35 * reach + 1)
    current = grid.cells[y0:y1, x0:x1]
    land = current != Terrain.WATER
    out = current.copy()

    if kind is StampKind.RIVER:
        out[dist <= reach - 1 + 0.01] = Terrain.WATER
    elif kind is StampKind.LAKE:
        out[dist <= size * (0.55 + 0.7 * noise)] = Terrain.WATER
    elif kind is StampKind.FOREST:
        out[(dist <= size * (0.6 + 0.6 * noise)) & land] = Terrain.FOREST
    elif kind is StampKind.DESERT:
        out[(dist <= size * (0.6 + 0.6 * noise)) & land] = Terrain.DESERT
    elif kind is StampKind.ISLAND:
        blob = dist <= size * (0.5 + 0.8 * noise)
        out[blob & ~land] = Terrain.PLAINS
        out[blob & ~land & (dist <= size * 0.4) & (noise > 0.55)] = Terrain.FOREST
    else:
        spine = size * 0.65 * (0.5 + noise)
        mountain = (dist <= spine) & land
        out[mountain] = Terrain.MOUNTAIN
        out[mountain & (dist <= spine * 0.45) & (noise > 0.5)] = Terrain.SNOW

    changed = np.argwhere(out != current)
    if len(changed) > MAX_STAMP_CELLS:
        msg = f"stamp would change more than {MAX_STAMP_CELLS} cells"
        raise StampError(msg)
    return {(x0 + int(cx), y0 + int(cy)): Terrain(int(out[cy, cx])) for cy, cx in changed.tolist()}
