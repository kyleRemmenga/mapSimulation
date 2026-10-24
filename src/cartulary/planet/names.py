"""Region names on a planet: generated deterministically, overridable by the DM, anchored to place.

The same idea as ``names`` for flat maps. Generated names are never stored; they are a function of
``(seed, region location, terrain, coast)``. A DM's name is a ``PlanetRegionName`` anchored to a
point on the sphere (latitude and longitude in degrees, north and east positive), and it names
whichever land region covers the nearest cell to that point, so it follows its place when the layout
is recomputed (a different region size) instead of a meaningless id. A point that is now sea names
nothing (it is "orphaned": kept, reported, and applied to no other region). Names are flavour: the
simulation never reads them.
"""

import math
import random
from collections.abc import Iterable
from typing import Annotated

import numpy as np
from pydantic import Field
from pydantic.dataclasses import dataclass as pydantic_dataclass

from cartulary.model import _STRICT_SHAPE, Name  # pyright: ignore[reportPrivateUsage]
from cartulary.names import _candidate, _roman  # pyright: ignore[reportPrivateUsage]
from cartulary.planet.regions import PlanetMap


@pydantic_dataclass(frozen=True, config=_STRICT_SHAPE)
class PlanetRegionName:
    """A DM-chosen region name, anchored to the point ``(lat, lon)`` of the sphere (degrees)."""

    lat: Annotated[float, Field(ge=-90.0, le=90.0, allow_inf_nan=False)]
    lon: Annotated[float, Field(ge=-180.0, le=180.0, allow_inf_nan=False)]
    name: Name


def _vector(lat: float, lon: float) -> tuple[float, float, float]:
    la, lo = math.radians(lat), math.radians(lon)
    return (math.cos(la) * math.cos(lo), math.cos(la) * math.sin(lo), math.sin(la))


def generate_names(pm: PlanetMap, seed: int) -> tuple[str, ...]:
    """A terrain-flavoured name per region (index == region id); duplicates get a Roman numeral."""
    seen: dict[str, int] = {}
    names: list[str] = []
    for region in pm.regions:
        x, y, z = region.centroid
        key = f"{seed}:planet-region-name:{round(x * 1000)}:{round(y * 1000)}:{round(z * 1000)}"
        base = _candidate(region, random.Random(key))
        seen[base] = seen.get(base, 0) + 1
        names.append(base if seen[base] == 1 else f"{base} {_roman(seen[base])}")
    return tuple(names)


def anchor_for(pm: PlanetMap, region: int) -> tuple[float, float]:
    """``(lat, lon)`` of the cell of ``region`` nearest its centroid (to anchor a name to)."""
    cells = np.flatnonzero(pm.labels == region)
    centre = np.array(pm.regions[region].centroid)
    nearest = int(cells[int(np.argmax(pm.sphere.points[cells] @ centre))])
    lat = float(pm.sphere.latitude[nearest])
    lon = float(pm.sphere.longitude[nearest])
    return round(lat, 6), round(lon, 6)


def resolve_region(pm: PlanetMap, override: PlanetRegionName) -> int | None:
    """The region covering the override's anchor now, or ``None`` if that spot is sea."""
    vec = np.array(_vector(override.lat, override.lon))
    label = int(pm.labels[int(np.argmax(pm.sphere.points @ vec))])
    return None if label < 0 else label


def resolve_names(
    pm: PlanetMap, seed: int, overrides: Iterable[PlanetRegionName]
) -> tuple[str, ...]:
    """Generated names with the DM's applied (later overrides win)."""
    names = list(generate_names(pm, seed))
    for override in overrides:
        target = resolve_region(pm, override)
        if target is not None:
            names[target] = override.name
    return tuple(names)


def orphaned(pm: PlanetMap, overrides: Iterable[PlanetRegionName]) -> tuple[PlanetRegionName, ...]:
    return tuple(o for o in overrides if resolve_region(pm, o) is None)
