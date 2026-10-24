"""Planet terrain from 3-D noise, so there is no seam, no edge and no pole to special-case.

Mirrors ``mapgen.generate_terrain`` for the flat map: elevation noise picks the sea level for a
template's land share, then height and moisture quantiles pick mountains, snow, desert and forest.
Differences: the noise is sampled on the sphere, and there is no pull toward a central landmass
(a planet has no centre) and no forced ocean border. Latitude matters instead: the poles are cold
(snow at lower heights) and the dry belts of the subtropics lean toward desert.
"""

import numpy as np
from numpy.typing import NDArray

from cartulary.mapgen import (
    _PROFILES,  # pyright: ignore[reportPrivateUsage]
    Template,
    crater_field,
    trench_field,
)
from cartulary.mapgrid import Terrain
from cartulary.planet.sphere import Sphere

_SALT = 0x706C616E  # "plan"
_MASK = np.uint64(0xFFFFFFFFFFFFFFFF)


def _hash(
    ix: NDArray[np.int64], iy: NDArray[np.int64], iz: NDArray[np.int64], seed: int
) -> NDArray[np.float64]:
    """A lattice value in [0, 1) for integer corners, from a splitmix-style integer hash."""
    with np.errstate(over="ignore"):
        h = (
            ix.astype(np.uint64) * np.uint64(0x9E3779B97F4A7C15)
            + iy.astype(np.uint64) * np.uint64(0xC2B2AE3D27D4EB4F)
            + iz.astype(np.uint64) * np.uint64(0x165667B19E3779F9)
            + np.uint64(seed & 0xFFFFFFFFFFFFFFFF)
        ) & _MASK
        h ^= h >> np.uint64(30)
        h = (h * np.uint64(0xBF58476D1CE4E5B9)) & _MASK
        h ^= h >> np.uint64(27)
        h = (h * np.uint64(0x94D049BB133111EB)) & _MASK
        h ^= h >> np.uint64(31)
    return (h >> np.uint64(11)).astype(np.float64) / float(1 << 53)


def _smooth(t: NDArray[np.float64]) -> NDArray[np.float64]:
    return t * t * (3.0 - 2.0 * t)


def value_noise3(points: NDArray[np.float64], seed: int) -> NDArray[np.float64]:
    """Smooth 3-D noise in [0, 1) at ``points`` (lattice spacing 1), trilinearly interpolated."""
    base = np.floor(points).astype(np.int64)
    frac = points - base
    fx, fy, fz = (_smooth(frac[:, k]) for k in range(3))
    out = np.zeros(len(points))
    for dx in (0, 1):
        for dy in (0, 1):
            for dz in (0, 1):
                corner = _hash(base[:, 0] + dx, base[:, 1] + dy, base[:, 2] + dz, seed)
                wx = fx if dx else 1.0 - fx
                wy = fy if dy else 1.0 - fy
                wz = fz if dz else 1.0 - fz
                out += corner * wx * wy * wz
    return out


def fbm3(
    points: NDArray[np.float64], seed: int, frequency: float, octaves: int = 4
) -> NDArray[np.float64]:
    """Fractal noise in [0, 1]: ``octaves`` layers, each twice as fine and half as strong."""
    total = np.zeros(len(points))
    amplitude, norm = 1.0, 0.0
    for octave in range(octaves):
        total += amplitude * value_noise3(points * frequency * 2.0**octave, seed * 31 + octave)
        norm += amplitude
        amplitude *= 0.5
    total /= norm
    low, high = float(total.min()), float(total.max())
    return (total - low) / (high - low) if high > low else np.zeros(len(points))


def _tidy(sphere: Sphere, land: NDArray[np.bool_]) -> NDArray[np.bool_]:
    """Drop one-cell islands and fill one-cell pools (as the flat generator does)."""
    out = land.copy()
    for cell, around in enumerate(sphere.neighbors):
        near = land[list(around)]
        if land[cell] and not near.any():
            out[cell] = False
        elif not land[cell] and near.all():
            out[cell] = True
    return out


def generate_planet_terrain(template: Template, sphere: Sphere, seed: int) -> NDArray[np.uint8]:
    """A terrain (``Terrain`` value) for every cell of ``sphere``; deterministic in all inputs."""
    profile = _PROFILES[Template(template)]
    key = (seed * 1_000_003 + _SALT) & 0x7FFFFFFF
    p = sphere.points
    scale = profile.base_scale * 0.5  # lattice cells per unit length: a few features per radius
    noise = fbm3(p, key, scale)
    if profile.ridged:
        noise = 1.0 - np.abs(2.0 * noise - 1.0)
    moisture = fbm3(p, key + 1, scale * 1.25)
    fine = fbm3(p, key + 2, scale * 4.0, octaves=3)
    elevation = noise + profile.coast * (fine - 0.5)
    # Later templates' extra features, drawn after the original ones (and only when asked for).
    if profile.rift:
        elevation = elevation - profile.rift * trench_field(fbm3(p, key + 3, scale * 1.5, 3), 0.06)
    if profile.craters:
        crng = np.random.default_rng([key, 4])
        centres = crng.normal(size=(profile.craters, 3))
        centres /= np.linalg.norm(centres, axis=1, keepdims=True)
        radii = 0.12 + 0.3 * crng.random(profile.craters) ** 2
        elevation = elevation + crater_field(p, centres, radii)

    sea_level = float(np.quantile(elevation, 1.0 - profile.land))
    land = _tidy(sphere, elevation > sea_level)
    if not land.any():
        land[0] = True

    cold = np.abs(sphere.latitude) / 90.0  # 0 at the equator, 1 at a pole
    polar = 0.45 if profile.polar is None else profile.polar
    belt = 0.18 if profile.belt is None else profile.belt
    heights = elevation[land] + polar * cold[land] ** 3  # the poles are cold: snow forms low
    dry_belt = np.exp(-(((np.abs(sphere.latitude[land]) - 25.0) / 12.0) ** 2))
    moist = moisture[land] - belt * dry_belt
    high = np.quantile(heights, 1.0 - profile.mountain)
    peak = np.quantile(heights, 1.0 - profile.snow)
    dry = np.quantile(moist, profile.desert)
    wet = np.quantile(moist, 1.0 - profile.forest)
    kind = np.full(heights.shape, Terrain.PLAINS, dtype=np.uint8)
    kind[moist >= wet] = Terrain.FOREST
    kind[(moist <= dry) & (heights < high)] = Terrain.DESERT
    kind[heights >= high] = Terrain.MOUNTAIN
    kind[heights >= peak] = Terrain.SNOW
    cells = np.full(sphere.count, Terrain.WATER, dtype=np.uint8)
    cells[land] = kind
    return cells
