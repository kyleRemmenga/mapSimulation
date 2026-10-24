"""Draw a planet two ways from one lookup: an equirectangular map and an orthographic globe.

``cell_raster`` finds, once, the cell under every pixel of a longitude/latitude image. A flat
projection is that raster coloured per cell; a globe maps each screen pixel back to a longitude and
latitude and reads the same raster, so both views always agree. The browser can do exactly this
with the raster as an array (``globe_pixels`` is the reference for that maths).
"""

import math

import numpy as np
from numpy.typing import NDArray

from cartulary.mapgrid import DEFAULT_PALETTE, Terrain
from cartulary.planet.sphere import Sphere

_CHUNK_ENTRIES = 2**23  # pixel x cell products held at once (about 64 MB of float64)


def _directions(width: int, height: int) -> NDArray[np.float64]:
    """Unit vectors of the pixel centres of a ``width`` x ``height`` equirectangular image."""
    lon = (np.arange(width) + 0.5) / width * 2.0 * math.pi - math.pi
    lat = math.pi / 2.0 - (np.arange(height) + 0.5) / height * math.pi
    lon_grid, lat_grid = np.meshgrid(lon, lat)
    return np.stack(
        [
            (np.cos(lat_grid) * np.cos(lon_grid)).ravel(),
            (np.cos(lat_grid) * np.sin(lon_grid)).ravel(),
            np.sin(lat_grid).ravel(),
        ],
        axis=1,
    )


def nearest_cells(sphere: Sphere, directions: NDArray[np.float64]) -> NDArray[np.int32]:
    """The cell nearest each unit vector in ``directions`` (an (n, 3) array).

    A coarse set of directions is matched against every cell, and each direction then walks the
    sphere's neighbour graph from the cell of its nearest coarse neighbour to the nearest cell: the
    graph is close to a Delaunay triangulation, on which that walk always ends at the nearest
    point, so this agrees with a brute-force search while costing a few dozen steps per pixel.
    """
    points = sphere.points
    coarse = _directions(64, 32)
    first = np.empty(len(coarse), dtype=np.int64)
    chunk = max(1, _CHUNK_ENTRIES // len(points))
    for start in range(0, len(coarse), chunk):
        first[start : start + chunk] = (coarse[start : start + chunk] @ points.T).argmax(axis=1)
    lon = np.arctan2(directions[:, 1], directions[:, 0])
    lat = np.arcsin(np.clip(directions[:, 2], -1.0, 1.0))
    col = np.clip(((lon + math.pi) / (2.0 * math.pi) * 64).astype(np.intp), 0, 63)
    row = np.clip(((math.pi / 2.0 - lat) / math.pi * 32).astype(np.intp), 0, 31)
    guess = first[row * 64 + col]
    table = np.array(
        [list(around) + [cell] * (6 - len(around)) for cell, around in enumerate(sphere.neighbors)],
        dtype=np.int64,
    )
    for _ in range(200):
        around = np.concatenate([guess[:, None], table[guess]], axis=1)  # (n, 7)
        score = np.einsum("nk,nck->nc", directions, points[around])
        best = around[np.arange(len(guess)), score.argmax(axis=1)]
        if np.array_equal(best, guess):
            break
        guess = best
    return guess.astype(np.int32)


def cell_raster(sphere: Sphere, width: int, height: int) -> NDArray[np.int32]:
    """The nearest cell for each pixel of a ``width`` x ``height`` equirectangular image.

    Row 0 is the north pole's edge and column 0 is longitude -180; pixel centres are sampled.
    """
    return nearest_cells(sphere, _directions(width, height)).reshape(height, width)


def terrain_colors(cells: NDArray[np.uint8]) -> NDArray[np.uint8]:
    """An (cells, 3) RGB colour per cell from the default terrain palette."""
    lut = np.array([DEFAULT_PALETTE[Terrain(t)] for t in range(len(Terrain))], dtype=np.uint8)
    return lut[cells]


def flat_pixels(raster: NDArray[np.int32], colors: NDArray[np.uint8]) -> NDArray[np.uint8]:
    """The equirectangular image: each pixel takes the colour of its cell."""
    return colors[raster]


def _view_basis(
    lon0: float, lat0: float
) -> tuple[NDArray[np.float64], NDArray[np.float64], NDArray[np.float64]]:
    """The world-frame unit vectors (screen right, screen up, toward the viewer) for a view
    centred on (``lon0``, ``lat0``) degrees."""
    lam, phi = math.radians(lon0), math.radians(lat0)
    east = np.array([-math.sin(lam), math.cos(lam), 0.0])
    north = np.array(
        [-math.sin(phi) * math.cos(lam), -math.sin(phi) * math.sin(lam), math.cos(phi)]
    )
    toward = np.array([math.cos(phi) * math.cos(lam), math.cos(phi) * math.sin(lam), math.sin(phi)])
    return east, north, toward


def globe_point(
    px: float, py: float, size: int, lon0: float, lat0: float
) -> tuple[float, float] | None:
    """The (longitude, latitude) in degrees under screen position (``px``, ``py``) of a ``size``
    square globe view (origin top-left, y down), or None outside the disc. A click on the globe."""
    sx, sy = px / size * 2.0 - 1.0, -(py / size * 2.0 - 1.0)
    rest = 1.0 - sx * sx - sy * sy
    if rest < 0.0:
        return None
    east, north, toward = _view_basis(lon0, lat0)
    world = sx * east + sy * north + math.sqrt(rest) * toward
    return (
        math.degrees(math.atan2(world[1], world[0])),
        math.degrees(math.asin(max(-1.0, min(1.0, float(world[2]))))),
    )


def globe_position(
    lon: float, lat: float, size: int, lon0: float, lat0: float
) -> tuple[float, float] | None:
    """Where (``lon``, ``lat``) appears on a ``size`` square globe view, or None if it is on the
    far side (so a marker or label there is hidden). The inverse of ``globe_point``."""
    lam, phi = math.radians(lon), math.radians(lat)
    world = np.array([math.cos(phi) * math.cos(lam), math.cos(phi) * math.sin(lam), math.sin(phi)])
    east, north, toward = _view_basis(lon0, lat0)
    if float(world @ toward) < 0.0:
        return None
    return (
        (float(world @ east) + 1.0) / 2.0 * size,
        (1.0 - float(world @ north)) / 2.0 * size,
    )


def globe_pixels(
    raster: NDArray[np.int32],
    colors: NDArray[np.uint8],
    *,
    lon0: float,
    lat0: float,
    size: int,
    background: tuple[int, int, int] = (14, 18, 28),
) -> NDArray[np.uint8]:
    """An orthographic view of the planet centred on (``lon0``, ``lat0``) degrees, ``size`` square.

    Each pixel inside the disc is the point of the sphere facing the viewer there; it is turned
    back to a longitude and latitude and read from ``raster``. Outside the disc is ``background``.
    """
    height, width = raster.shape
    half = (np.arange(size) + 0.5) / size * 2.0 - 1.0
    sx, sy = np.meshgrid(half, -half)  # screen: x to the right, y up
    inside = sx * sx + sy * sy <= 1.0
    sz = np.sqrt(np.clip(1.0 - sx * sx - sy * sy, 0.0, 1.0))  # toward the viewer
    east, north, toward = _view_basis(lon0, lat0)  # (the viewer looks at lon0, lat0)
    world = sx[..., None] * east + sy[..., None] * north + sz[..., None] * toward
    lon = np.arctan2(world[..., 1], world[..., 0])
    lat = np.arcsin(np.clip(world[..., 2], -1.0, 1.0))
    col = np.clip(((lon + math.pi) / (2.0 * math.pi) * width).astype(np.intp), 0, width - 1)
    row = np.clip(((math.pi / 2.0 - lat) / math.pi * height).astype(np.intp), 0, height - 1)
    image = np.empty((size, size, 3), dtype=np.uint8)
    image[:] = background
    image[inside] = colors[raster[row[inside], col[inside]]]
    return image
