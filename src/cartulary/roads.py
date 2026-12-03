"""Roads: a mask of cells laid over the terrain, and the region borders they cross.

Coordinate convention: as ``mapgrid``: cells are ``(x, y)`` (column, row from the top-left), a mask
is indexed ``[y, x]``, and one cell is one cell of the terrain grid.

A road never changes terrain, region ids or the layout fingerprint: it is an overlay read after the
regions are built. Two regions are *linked* when one road runs from a cell of one into a cell of
the other, either directly (road cells touching, diagonals included) or across a narrow stretch of
water (a bridge: a run of at most ``MAX_BRIDGE_CELLS`` road cells over water joins the land cells on
either side; a longer run, such as a road laid along a river or over a strait, joins nothing). The
simulation reads the links through ``RegionGraph.road`` and eases the barrier of the border between
*neighbouring* regions (``SimParams.road_effect``), so a bridge helps across a river, not the sea.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

import numpy as np

if TYPE_CHECKING:
    from collections.abc import Iterable

    from numpy.typing import NDArray

MAX_BRIDGE_CELLS = (
    4  # a road over more water than this is a causeway or a road beside a river, not a bridge
)
_STEPS = tuple((dy, dx) for dy in (-1, 0, 1) for dx in (-1, 0, 1) if (dy, dx) != (0, 0))


def apply_edits(
    mask: NDArray[np.bool_], edits: Iterable[tuple[int, int, bool]], *, strict: bool = True
) -> NDArray[np.bool_]:
    """A copy of ``mask`` with the DM's edits applied in order: ``(x, y, True)`` lays a road cell
    and ``(x, y, False)`` clears one. A cell outside the map raises ``IndexError`` (``strict``) or
    is skipped (a saved project must stay readable if its map shrank)."""
    height, width = mask.shape
    out = mask.copy()
    for x, y, road in edits:
        if not (0 <= x < width and 0 <= y < height):
            if strict:
                msg = f"road cell ({x}, {y}) is outside the {width}x{height} map"
                raise IndexError(msg)
            continue
        out[y, x] = road
    return out


def compact_edits(
    picture: NDArray[np.bool_], edits: Iterable[tuple[int, int, bool]]
) -> list[tuple[int, int, bool]]:
    """The edits that matter over ``picture`` (the picture's own roads): the last edit of each cell,
    without those that leave the cell as the picture has it, in row-major order. Applying the result
    to ``picture`` gives the same mask as applying ``edits``, so an eraser passed over bare ground
    leaves nothing behind. Cells outside the map are dropped."""
    height, width = picture.shape
    last: dict[tuple[int, int], bool] = {}
    for x, y, road in edits:
        if 0 <= x < width and 0 <= y < height:
            last[(y, x)] = road
    return [(x, y, road) for (y, x), road in sorted(last.items()) if road != bool(picture[y, x])]


def road_links(labels: NDArray[np.int32], mask: NDArray[np.bool_]) -> dict[tuple[int, int], float]:
    """The pairs of regions a road joins, keyed ``(low id, high id)``, each with strength 1.0.

    ``labels`` is the region id per cell (-1 for water) and ``mask`` the road cells, both ``[y, x]``
    and the same shape. Road cells of land that touch (diagonals count) join their regions. A road
    over water is a bridge: the land road cells touching one connected run of water road cells are
    all joined. Only pairs of different regions are reported; whether they border each other is for
    the caller (the engine only asks about neighbours).
    """
    if labels.shape != mask.shape:
        msg = "labels and mask must have the same shape"
        raise ValueError(msg)
    height, width = mask.shape
    land = mask & (labels >= 0)
    links: dict[tuple[int, int], float] = {}

    # land to land: every pair of touching road cells with different regions
    for dy, dx in ((0, 1), (1, 0), (1, 1), (1, -1)):
        ys = slice(0, height - dy)
        a_xs, b_xs = (
            (slice(0, width - dx), slice(dx, width))
            if dx >= 0
            else (
                slice(-dx, width),
                slice(0, width + dx),
            )
        )
        a, b = labels[ys, a_xs], labels[dy:, b_xs]
        both = land[ys, a_xs] & land[dy:, b_xs] & (a != b)
        for u, v in np.unique(np.stack([a[both], b[both]], axis=1), axis=0).tolist():
            links[(min(u, v), max(u, v))] = 1.0

    # bridges: a run of water road cells joins the land road cells it touches
    water = mask & (labels < 0)
    seen = np.zeros_like(mask)
    for y0, x0 in zip(*(c.tolist() for c in np.nonzero(water)), strict=True):
        if seen[y0, x0]:
            continue
        touched: set[int] = set()
        stack = [(y0, x0)]
        seen[y0, x0] = True
        size = 0
        while stack:
            y, x = stack.pop()
            size += 1
            for dy, dx in _STEPS:
                ny, nx = y + dy, x + dx
                if not (0 <= ny < height and 0 <= nx < width) or not mask[ny, nx]:
                    continue
                if labels[ny, nx] >= 0:
                    touched.add(int(labels[ny, nx]))
                elif not seen[ny, nx]:
                    seen[ny, nx] = True
                    stack.append((ny, nx))
        if size > MAX_BRIDGE_CELLS:  # (a road along a river or over a strait is no bridge)
            continue
        ordered = sorted(touched)
        for i, u in enumerate(ordered):
            for v in ordered[i + 1 :]:
                links[(u, v)] = 1.0
    return links
