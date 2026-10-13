"""Region names: generated deterministically, overridable by the DM, anchored to geography.

Generated names are never stored. They are recomputed from ``(seed, region)`` so a project
file stays small and the same map always reads the same. The DM's own names are stored as
``RegionName`` overrides, each *anchored to a map cell* inside the region when it was named.
If the region layout is later recomputed (new seed, different target size, terrain
corrections), an override follows its place on the map rather than a now-meaningless id.
"""

import random
from collections.abc import Iterable

import numpy as np

from mapsimulation.mapgrid import Terrain
from mapsimulation.model import RegionName
from mapsimulation.regions import Region, RegionMap

_STEMS_A = (
    "Kar", "Vel", "Dun", "Mor", "Eld", "Ash", "Thorn", "Wyn", "Bran", "Sol", "Ire", "Oak",
    "Gal", "Hel", "Rav", "Tar", "Fen", "Cal", "Os", "Lor",
)  # fmt: skip
_STEMS_B = (
    "gard", "moor", "wick", "ford", "mere", "dale", "holt", "stead", "fell", "haven", "vale",
    "ley", "ton", "wyn", "crest",
)  # fmt: skip
_NOUNS: dict[Terrain, tuple[str, ...]] = {
    Terrain.PLAINS: ("Plains", "Fields", "Downs", "Vale", "Meadows", "Heath"),
    Terrain.FOREST: ("Wood", "Weald", "Forest", "Greenwood", "Grove"),
    Terrain.MOUNTAIN: ("Peaks", "Crags", "Highlands", "Heights", "Spine"),
    Terrain.DESERT: ("Wastes", "Sands", "Dunes", "Barrens"),
    Terrain.SNOW: ("Frost", "Tundra", "Icefields", "Whitelands"),
    Terrain.WATER: ("Waters",),  # regions are land-only; kept so the table is total
}
_COASTAL_NOUNS = ("Coast", "Shore", "Bay", "Strand", "Reach")
_COASTAL_SHARE = 0.4
_ROMAN = ((10, "X"), (9, "IX"), (5, "V"), (4, "IV"), (1, "I"))


def generate_names(regions: RegionMap, seed: int) -> tuple[str, ...]:
    """A terrain-flavoured name for every region (index == region id).

    Each name is a function of ``(seed, region location, terrain, coast)`` only, so editing
    one part of the map does not rename the rest. Duplicates (rare) get a Roman numeral in
    region order: "Karmoor Wood", "Karmoor Wood II", ...
    """
    seen: dict[str, int] = {}
    names: list[str] = []
    for region in regions.regions:
        cx, cy = region.centroid
        rng = random.Random(f"{seed}:region-name:{round(cx)}:{round(cy)}")
        base = _candidate(region, rng)
        seen[base] = seen.get(base, 0) + 1
        names.append(base if seen[base] == 1 else f"{base} {_roman(seen[base])}")
    return tuple(names)


def _candidate(region: Region, rng: random.Random) -> str:
    stem = rng.choice(_STEMS_A) + rng.choice(_STEMS_B)
    use_coastal = rng.random() < _COASTAL_SHARE
    nouns = _COASTAL_NOUNS if region.coastal and use_coastal else _NOUNS[region.dominant_terrain]
    noun = rng.choice(nouns)
    return f"{stem} {noun}" if rng.random() < 0.6 else f"The {noun} of {stem}"


def _roman(n: int) -> str:
    out = ""
    for value, numeral in _ROMAN:
        while n >= value:
            out += numeral
            n -= value
    return out


def anchor_for(regions: RegionMap, region: int) -> tuple[int, int]:
    """A cell inside ``region`` (the one nearest its centroid) to anchor a DM name to."""
    cx, cy = regions.regions[region].centroid
    ys, xs = np.nonzero(regions.labels == region)
    nearest = int(np.argmin((xs - cx) ** 2 + (ys - cy) ** 2))
    return int(xs[nearest]), int(ys[nearest])


def resolve_region(regions: RegionMap, override: RegionName) -> int | None:
    """Region covering the override's anchor cell now, or ``None`` if the cell is no longer land."""
    if 0 <= override.x < regions.width and 0 <= override.y < regions.height:
        here = regions.region_at(override.x, override.y)
        if here is not None:
            return here.id
    return None


def resolve_names(
    regions: RegionMap, seed: int, overrides: Iterable[RegionName]
) -> tuple[str, ...]:
    """Generated names with the DM's overrides applied (later overrides win)."""
    names = list(generate_names(regions, seed))
    for override in overrides:
        target = resolve_region(regions, override)
        if target is not None:
            names[target] = override.name
    return tuple(names)


def orphaned(regions: RegionMap, overrides: Iterable[RegionName]) -> tuple[RegionName, ...]:
    """Overrides whose anchor cell is no longer land (so they name nothing right now)."""
    return tuple(o for o in overrides if resolve_region(regions, o) is None)
