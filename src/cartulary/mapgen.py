"""Procedural starting maps: template + seed -> terrain grid (and a palette PNG).

Coordinate convention (same as ``mapgrid``): cells are ``(x, y)`` with ``x`` the column
(left to right) and ``y`` the row (top to bottom), origin top-left; numpy arrays are
indexed ``[y, x]``. One cell is one pixel of the rendered PNG; there are no physical units.

Generation is a pure function of ``(template, width, height, seed)``: one
``numpy.random.Generator`` is seeded from those inputs, so the same inputs always give the
same grid (independent of ``PYTHONHASHSEED``). The result is rendered with
``DEFAULT_PALETTE`` so it round-trips exactly through ``mapgrid.classify_pixels`` and can be
stored as an ordinary project map image.
"""

from __future__ import annotations

import heapq
from dataclasses import dataclass
from enum import StrEnum
from io import BytesIO
from typing import TYPE_CHECKING

import numpy as np
from PIL import Image

from cartulary.mapgrid import DEFAULT_PALETTE, Terrain, TerrainGrid

if TYPE_CHECKING:
    from numpy.typing import NDArray

MIN_DIMENSION = 16
MAX_DIMENSION = 512
DEFAULT_DIMENSION = 128
_MAX_LANDMASSES = 16
_NEIGHBORS = ((1, 0), (-1, 0), (0, 1), (0, -1))
_SEED_SALT = 0x6D617067  # "mapg": keeps this stream apart from other seeded phases


class Template(StrEnum):
    CONTINENT = "continent"
    ISLANDS = "islands"
    MOUNTAINOUS = "mountainous"
    RIVER_VALLEY = "river_valley"
    ARCHIPELAGO = "archipelago"
    WASTES = "wastes"
    TUNDRA = "tundra"
    PANGAEA = "pangaea"
    STEPPE = "steppe"
    HIGHLANDS = "highlands"
    DESERT_WORLD = "desert_world"
    DRY_WORLD = "dry_world"
    ICE_WORLD = "ice_world"
    RIFT = "rift"
    CRATERED = "cratered"
    JUNGLE = "jungle"
    MARSH = "marsh"


@dataclass(frozen=True)
class _Profile:
    land: float  # target share of cells that are land
    falloff: float  # 0 = noise only, 1 = strongly pulled toward one central landmass
    ridged: bool  # ridged noise gives mountain chains instead of blobs
    tilt: float  # slope across the map (river valleys drain from one side to the other)
    base_scale: int  # coarse noise cells across the map; higher = more, smaller features
    mountain: float  # share of land that is mountain (snow caps the highest part)
    snow: float
    desert: float
    forest: float
    rivers: int
    coast: float = 0.0  # amplitude of fine noise on the height field: bays, capes, peninsulas
    lakes: int = 0  # inland lakes dropped into the lowest interior ground
    # Later additions. Each is off by default and only draws when on, so the original
    # templates' noise streams (and maps) are untouched.
    craters: int = 0  # impact craters: a bowl (low ground, may flood) ringed by a raised rim
    rift: float = 0.0  # depth of trenches (rift valleys, canyons) along a noise contour
    polar: float | None = None  # cold toward the poles; None = planet default, flat none
    belt: float | None = None  # dry subtropical belts; None = planet default, flat none


_PROFILES: dict[Template, _Profile] = {
    Template.CONTINENT: _Profile(0.45, 0.9, False, 0.0, 4, 0.12, 0.02, 0.08, 0.25, 2, 0.25, 2),
    Template.ISLANDS: _Profile(0.28, 0.1, False, 0.0, 7, 0.08, 0.01, 0.03, 0.25, 0, 0.2, 0),
    Template.MOUNTAINOUS: _Profile(0.55, 0.5, True, 0.0, 4, 0.35, 0.08, 0.03, 0.20, 2, 0.2, 1),
    Template.RIVER_VALLEY: _Profile(0.6, 0.35, False, 0.6, 4, 0.12, 0.02, 0.04, 0.25, 4, 0.2, 1),
    # a few large islands, between the one continent and a scatter of small ones
    Template.ARCHIPELAGO: _Profile(0.38, 0.25, False, 0.0, 5, 0.12, 0.02, 0.06, 0.25, 1, 0.25, 1),
    # dry, broken country: desert over most of it, ridges, one or two rivers
    Template.WASTES: _Profile(0.6, 0.45, True, 0.0, 4, 0.15, 0.02, 0.5, 0.05, 1, 0.15, 0),
    # cold land: heavy snow and mountain, thin forest, little desert
    Template.TUNDRA: _Profile(0.5, 0.7, True, 0.0, 4, 0.3, 0.3, 0.0, 0.2, 2, 0.25, 2),
    # one great landmass: few, huge noise features and a strong pull to the middle
    Template.PANGAEA: _Profile(0.58, 0.95, False, 0.0, 3, 0.14, 0.02, 0.1, 0.3, 3, 0.3, 3),
    # open grassland: mostly plains, thin forest, soft relief
    Template.STEPPE: _Profile(0.8, 0.5, False, 0.0, 3, 0.05, 0.01, 0.12, 0.08, 3, 0.15, 1),
    # high, ridged country with little lowland
    Template.HIGHLANDS: _Profile(0.7, 0.5, True, 0.0, 5, 0.5, 0.15, 0.02, 0.3, 3, 0.2, 2),
    # a sea of dunes with ridges and dry belts; water is scarce
    Template.DESERT_WORLD: _Profile(
        0.85, 0.3, True, 0.0, 4, 0.08, 0.0, 0.75, 0.02, 1, 0.15, 0, 0, 0.0, 0.1, 0.25
    ),
    # land fills almost everything; the sea is the exception, a few inland seas and gulfs
    Template.DRY_WORLD: _Profile(
        0.95, 0.1, False, 0.0, 4, 0.14, 0.02, 0.3, 0.12, 2, 0.3, 0, 0, 0.0, 0.1, 0.3
    ),
    # frozen over: snow and bare mountain, only a little forest at the equator
    Template.ICE_WORLD: _Profile(
        0.55, 0.4, False, 0.0, 4, 0.22, 0.5, 0.0, 0.06, 1, 0.25, 1, 0, 0.0, 0.7, 0.0
    ),
    # land split by long narrow rift valleys that flood into seas and canyons
    Template.RIFT: _Profile(
        0.7, 0.4, True, 0.0, 3, 0.25, 0.03, 0.2, 0.15, 1, 0.1, 0, 0, 0.8, None, None
    ),
    # airless rock: craters with raised rims, bare ground, no forest
    Template.CRATERED: _Profile(
        0.92, 0.1, True, 0.0, 5, 0.3, 0.0, 0.4, 0.0, 0, 0.1, 0, 26, 0.0, 0.0, 0.0
    ),
    # hot, wet and green: forest over most of it, many rivers and lakes
    Template.JUNGLE: _Profile(
        0.52, 0.5, False, 0.0, 5, 0.06, 0.0, 0.0, 0.7, 5, 0.35, 5, 0, 0.0, 0.0, 0.0
    ),
    # flat drowned country: plains and wood broken up by lakes and waterways
    Template.MARSH: _Profile(
        0.55, 0.3, False, 0.0, 6, 0.02, 0.0, 0.0, 0.5, 4, 0.45, 8, 0, 0.3, 0.0, 0.0
    ),
}


def _smooth(t: NDArray[np.float64]) -> NDArray[np.float64]:
    return t * t * (3.0 - 2.0 * t)


def _value_noise(
    rng: np.random.Generator, height: int, width: int, cells: int
) -> NDArray[np.float64]:
    """Smooth noise in [0, 1): random lattice values, smoothstep-interpolated."""
    lattice = rng.random((cells + 2, cells + 2))
    ys = np.linspace(0.0, cells, height, endpoint=False)
    xs = np.linspace(0.0, cells, width, endpoint=False)
    y0, x0 = ys.astype(np.intp), xs.astype(np.intp)
    fy = _smooth(ys - y0)[:, None]
    fx = _smooth(xs - x0)[None, :]
    top = lattice[y0][:, x0] * (1 - fx) + lattice[y0][:, x0 + 1] * fx
    bottom = lattice[y0 + 1][:, x0] * (1 - fx) + lattice[y0 + 1][:, x0 + 1] * fx
    return top * (1 - fy) + bottom * fy


def fbm(
    rng: np.random.Generator, height: int, width: int, base: int, octaves: int = 4
) -> NDArray[np.float64]:
    """Fractal noise normalised to [0, 1]."""
    total = np.zeros((height, width))
    amplitude, norm = 1.0, 0.0
    for octave in range(octaves):
        total += amplitude * _value_noise(rng, height, width, base * 2**octave)
        norm += amplitude
        amplitude *= 0.5
    return total / norm


def crater_field(
    coords: NDArray[np.float64],
    centres: NDArray[np.float64],
    radii: NDArray[np.float64],
) -> NDArray[np.float64]:
    """Relief of impact craters at ``coords`` (N x k): a bowl inside each, a raised rim at its edge.

    ``centres`` is (M x k) in the same space as ``coords``; ``radii`` has length M. Works in any
    dimension (flat map: cell units; planet: unit-sphere chords). Bowl depth is negative.
    """
    out = np.zeros(len(coords))
    for centre, radius in zip(centres, radii, strict=True):
        d = np.sqrt(((coords - centre) ** 2).sum(axis=1)) / float(radius)
        out += np.where(d < 1.0, -0.5 * (1.0 - d * d), 0.0)
        out += 0.25 * np.exp(-(((d - 1.0) / 0.18) ** 2))
    return out


def trench_field(noise: NDArray[np.float64], width: float = 0.05) -> NDArray[np.float64]:
    """1 along the 0.5 contour of ``noise`` (long winding lines), falling to 0 within ``width``."""
    return np.exp(-(((noise - 0.5) / width) ** 2))


def _components(land: NDArray[np.bool_]) -> tuple[NDArray[np.int32], list[int]]:
    """Label 4-connected land components 0..n-1 (row-major discovery); water is -1."""
    height, width = land.shape
    is_land = land.tolist()
    labels = [[-1] * width for _ in range(height)]
    sizes: list[int] = []
    for y0 in range(height):
        for x0 in range(width):
            if not is_land[y0][x0] or labels[y0][x0] >= 0:
                continue
            ident = len(sizes)
            labels[y0][x0] = ident
            stack = [(x0, y0)]
            count = 0
            while stack:
                x, y = stack.pop()
                count += 1
                for dx, dy in _NEIGHBORS:
                    nx, ny = x + dx, y + dy
                    if (
                        0 <= nx < width
                        and 0 <= ny < height
                        and is_land[ny][nx]
                        and labels[ny][nx] < 0
                    ):
                        labels[ny][nx] = ident
                        stack.append((nx, ny))
            sizes.append(count)
    return np.array(labels, dtype=np.int32).reshape(height, width), sizes


def _tidy(land: NDArray[np.bool_]) -> NDArray[np.bool_]:
    """Drop specks and keep only the largest landmasses so region/sea-link counts stay sane."""
    labels, sizes = _components(land)
    if not sizes:
        return land
    min_size = max(4, land.size // 400)
    order = sorted(range(len(sizes)), key=lambda i: (-sizes[i], i))
    keep = [i for i in order[:_MAX_LANDMASSES] if sizes[i] >= min_size]
    if not keep:
        keep = order[:1]
    return np.isin(labels, np.array(keep, dtype=np.int32))


def _carve_river(
    land: NDArray[np.bool_], elevation: NDArray[np.float64], source: tuple[int, int]
) -> list[tuple[int, int]]:
    """Cheapest downhill-leaning path from ``source`` to the nearest water cell.

    Cost favours low ground, so the river runs toward the sea and meanders around ridges.
    Ties break on ``(y, x)`` so the path is deterministic.
    """
    height, width = land.shape
    start = (source[1], source[0])
    best: dict[tuple[int, int], float] = {start: 0.0}
    parent: dict[tuple[int, int], tuple[int, int]] = {}
    heap: list[tuple[float, int, int]] = [(0.0, start[0], start[1])]
    while heap:
        cost, y, x = heapq.heappop(heap)
        if cost > best.get((y, x), float("inf")):
            continue
        if not land[y, x] and (y, x) != start:
            path = [(x, y)]
            node = (y, x)
            while node in parent:
                node = parent[node]
                path.append((node[1], node[0]))
            return path
        for dx, dy in _NEIGHBORS:
            nx, ny = x + dx, y + dy
            if 0 <= nx < width and 0 <= ny < height:
                step = cost + 1.0 + 12.0 * float(elevation[ny, nx])
                if step < best.get((ny, nx), float("inf")):
                    best[(ny, nx)] = step
                    parent[(ny, nx)] = (y, x)
                    heapq.heappush(heap, (step, ny, nx))
    return []


def _add_rivers(
    land: NDArray[np.bool_], elevation: NDArray[np.float64], count: int
) -> NDArray[np.bool_]:
    """Carve up to ``count`` rivers from the highest ground; skip any that split a landmass."""
    out = land.copy()
    base_masses = len(_components(out)[1])
    spacing = max(4, min(land.shape) // 4)
    sources: list[tuple[int, int]] = []
    flat = np.where(land, elevation, -np.inf).ravel()
    for index in np.argsort(-flat, kind="stable").tolist():
        if len(sources) >= count or not np.isfinite(flat[index]):
            break
        y, x = divmod(index, land.shape[1])
        if all(abs(x - sx) + abs(y - sy) >= spacing for sx, sy in sources):
            sources.append((x, y))
    for sx, sy in sources:
        path = _carve_river(out, elevation, (sx, sy))
        if len(path) < 3:
            continue
        trial = out.copy()
        for x, y in path:
            trial[y, x] = False
        if len(_components(trial)[1]) <= base_masses:
            out = trial
    return out


def _grow(mask: NDArray[np.bool_]) -> NDArray[np.bool_]:
    """``mask`` plus its 4-neighbours."""
    out = mask.copy()
    out[1:, :] |= mask[:-1, :]
    out[:-1, :] |= mask[1:, :]
    out[:, 1:] |= mask[:, :-1]
    out[:, :-1] |= mask[:, 1:]
    return out


def _add_lakes(
    land: NDArray[np.bool_], elevation: NDArray[np.float64], count: int
) -> NDArray[np.bool_]:
    """Drop up to ``count`` small lakes into the lowest ground well inland.

    Centres lie at least four cells from other water and only cells more than two cells from
    water are carved, so a lake stays enclosed by land and cannot split a landmass (it may come
    out ragged near its edge); the lowest interior cells (basins) are chosen first and kept apart.
    Deterministic: ties break on the array order.
    """
    out = land.copy()
    near = ~land
    for _ in range(3):
        near = _grow(near)
    near2 = _grow(_grow(~land))
    interior = land & ~near
    if not interior.any():
        return out
    radius = 2 if min(land.shape) >= 64 else 1
    spacing = max(4, min(land.shape) // 4)
    flat = np.where(interior, elevation, np.inf).ravel()
    centres: list[tuple[int, int]] = []
    for index in np.argsort(flat, kind="stable").tolist():
        if len(centres) >= count or not np.isfinite(flat[index]):
            break
        y, x = divmod(index, land.shape[1])
        if all(abs(x - cx) + abs(y - cy) >= spacing for cx, cy in centres):
            centres.append((x, y))
    for cx, cy in centres:
        for y in range(max(0, cy - radius), min(land.shape[0], cy + radius + 1)):
            for x in range(max(0, cx - radius), min(land.shape[1], cx + radius + 1)):
                if abs(x - cx) + abs(y - cy) <= radius and out[y, x] and not near2[y, x]:
                    out[y, x] = False
    return out


def generate_terrain(template: Template, width: int, height: int, seed: int) -> TerrainGrid:
    """Generate a ``width`` x ``height`` map for ``template``; deterministic in all inputs."""
    if not (MIN_DIMENSION <= width <= MAX_DIMENSION and MIN_DIMENSION <= height <= MAX_DIMENSION):
        msg = f"width and height must be between {MIN_DIMENSION} and {MAX_DIMENSION}"
        raise ValueError(msg)
    profile = _PROFILES[Template(template)]
    rng = np.random.default_rng([seed, _SEED_SALT, width, height])

    noise = fbm(rng, height, width, profile.base_scale)
    if profile.ridged:
        noise = 1.0 - np.abs(2.0 * noise - 1.0)
    moisture = fbm(rng, height, width, profile.base_scale + 1)
    coast_noise = fbm(rng, height, width, profile.base_scale * 4, octaves=3)
    # Draws for later templates come after every original draw (and only when asked for).
    rift_noise = (
        fbm(rng, height, width, profile.base_scale * 2, octaves=3) if profile.rift else None
    )
    crater_centres = crater_radii = None
    if profile.craters:
        side = float(min(width, height))
        crater_centres = rng.random((profile.craters, 2)) * np.array([width / side, height / side])
        crater_radii = 0.04 + 0.12 * rng.random(profile.craters) ** 2

    yy, xx = np.mgrid[0:height, 0:width]
    u = (xx + 0.5) / width
    v = (yy + 0.5) / height
    centre = np.sqrt(((u - 0.5) * 2) ** 2 + ((v - 0.5) * 2) ** 2)
    elevation = (1 - profile.falloff) * noise + profile.falloff * (
        0.55 * noise + 0.45 * np.clip(1.0 - centre, 0.0, 1.0)
    )
    elevation = elevation + profile.tilt * (0.5 - u)
    elevation = elevation + profile.coast * (coast_noise - 0.5)
    if rift_noise is not None:
        elevation = elevation - profile.rift * trench_field(rift_noise)
    if crater_centres is not None and crater_radii is not None:
        side = float(min(width, height))
        pts = np.stack([(xx.ravel() + 0.5) / side, (yy.ravel() + 0.5) / side], axis=1)
        elevation = elevation + crater_field(pts, crater_centres, crater_radii).reshape(
            height, width
        )

    # Open ocean around the edge so landmasses never touch the border.
    margin = max(1, min(width, height) // 16)
    edge = np.zeros((height, width), dtype=np.bool_)
    edge[:margin, :] = edge[-margin:, :] = edge[:, :margin] = edge[:, -margin:] = True
    sea_level = float(np.quantile(elevation[~edge], 1.0 - profile.land))
    land = (elevation > sea_level) & ~edge
    land = _tidy(land)
    if profile.rivers:
        land = _add_rivers(land, elevation, profile.rivers)
        land = _tidy(land)
    if profile.lakes:
        land = _add_lakes(land, elevation, profile.lakes)
    if not land.any():
        land[height // 2, width // 2] = True

    cells = np.full((height, width), Terrain.WATER, dtype=np.uint8)
    cells[land] = Terrain.PLAINS
    heights = elevation[land]
    moist = moisture[land]
    lat = np.abs(2.0 * v - 1.0)[land]  # 0 at the middle row, 1 at the top and bottom edges
    if profile.polar:
        heights = heights + profile.polar * lat**3
    if profile.belt:
        moist = moist - profile.belt * np.exp(-(((lat - 0.28) / 0.13) ** 2))
    high = np.quantile(heights, 1.0 - profile.mountain)
    peak = np.quantile(heights, 1.0 - profile.snow)
    dry = np.quantile(moist, profile.desert)
    wet = np.quantile(moist, 1.0 - profile.forest)
    kind = np.full(heights.shape, Terrain.PLAINS, dtype=np.uint8)
    kind[(moist >= wet)] = Terrain.FOREST
    kind[(moist <= dry) & (heights < high)] = Terrain.DESERT
    kind[heights >= high] = Terrain.MOUNTAIN
    kind[heights >= peak] = Terrain.SNOW
    cells[land] = kind
    return TerrainGrid(cells)


def grid_to_png(grid: TerrainGrid) -> bytes:
    """Render with ``DEFAULT_PALETTE``, one pixel per cell, so classifying it returns ``grid``."""
    lut = np.zeros((len(Terrain), 3), dtype=np.uint8)
    for terrain, color in DEFAULT_PALETTE.items():
        lut[int(terrain)] = color
    buffer = BytesIO()
    Image.fromarray(lut[grid.cells], mode="RGB").save(buffer, format="PNG")
    return buffer.getvalue()
