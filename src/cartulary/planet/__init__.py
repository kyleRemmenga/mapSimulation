"""Planet mode: the same world, on a sphere (separate from the flat map for now).

``Sphere`` tiles a sphere with near-equal cells (a subdivided icosahedron) and knows who borders
whom; ``generate_planet_terrain`` gives each cell a terrain from 3-D noise; ``build_planet_regions``
groups land cells into regions on that neighbour graph and returns a ``PlanetMap``, which provides
the same ``RegionGraph`` the simulation reads from a flat ``RegionMap``. ``render`` draws a planet
as an equirectangular projection and as a globe, from one cell-per-pixel raster.

Coordinates: latitude runs -90 (south pole) to +90, longitude -180 to +180 east of the prime
meridian; a cell's position is the unit vector ``(x, y, z)`` with ``z`` toward the north pole,
``x`` toward (lat 0, lon 0) and ``y`` toward (lat 0, lon 90 E).
"""

from cartulary.planet.regions import PlanetMap, build_planet_regions
from cartulary.planet.sphere import Sphere, make_sphere
from cartulary.planet.terrain import generate_planet_terrain

__all__ = [
    "PlanetMap",
    "Sphere",
    "build_planet_regions",
    "generate_planet_terrain",
    "make_sphere",
]
