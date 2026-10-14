"""Preparing peoples for a run: homelands and random fill-in."""

import colorsys
import random

import numpy as np

from mapsimulation.model import People
from mapsimulation.project import ProjectError
from mapsimulation.sim.state import SimContext

_ONSET = ("Ka", "Ve", "Tor", "Mi", "Sa", "Dro", "El", "Ba", "Hu", "Ny", "Or", "Ze", "Al", "Gru")
_MIDDLE = ("ra", "li", "mo", "ven", "du", "sha", "ki", "ro", "tha", "ne")
_ENDING = ("ni", "dar", "mir", "kesh", "lund", "ath", "orn", "ia", "ek", "wen")
_TRAIT_RANGE = (0.1, 0.9)


def assign_homes(
    peoples: tuple[People, ...], ctx: SimContext, rng: random.Random
) -> dict[str, int]:
    """Homeland region per people: the DM's choice, else a well-spread free region.

    Peoples without a chosen homeland are spread over landmasses in proportion to their
    size (so a big continent gets more peoples than a small island) and, within a
    landmass, placed as far as possible from existing homelands. Raises ``ProjectError``
    if two peoples share a homeland or the map has too few regions.
    """
    regions = ctx.regions.regions
    homes: dict[str, int] = {}
    for people in peoples:
        if people.home_region is None:
            continue
        if people.home_region in homes.values():
            msg = f"{people.id}: region {people.home_region} is already another people's homeland"
            raise ProjectError(msg)
        homes[people.id] = people.home_region

    if len(homes) < len(peoples) and len(peoples) > len(regions):
        msg = "not enough habitable regions to place every people"
        raise ProjectError(msg)

    xs = np.array([r.centroid[0] for r in regions])
    ys = np.array([r.centroid[1] for r in regions])
    landmass = np.array([r.landmass for r in regions], dtype=np.intp)
    free = np.ones(len(regions), dtype=bool)
    nearest = np.full(len(regions), np.inf)  # squared distance to the closest homeland so far
    per_landmass = np.zeros(int(landmass.max()) + 1 if len(regions) else 0, dtype=np.intp)
    sizes = np.bincount(landmass) if len(regions) else np.zeros(0, dtype=np.intp)

    def place(region: int) -> None:
        free[region] = False
        per_landmass[landmass[region]] += 1
        np.minimum(nearest, (xs - xs[region]) ** 2 + (ys - ys[region]) ** 2, out=nearest)

    for region in homes.values():
        place(region)
    for people in peoples:
        if people.id in homes:
            continue
        if not free.any():
            msg = "not enough habitable regions to place every people"
            raise ProjectError(msg)
        # the landmass with the most land per people already living on it, among those with room
        has_room = np.bincount(landmass[free], minlength=len(sizes)) > 0
        crowding = np.where(has_room, sizes / (per_landmass + 1.0), -1.0)
        best_landmass = rng.choice(np.flatnonzero(crowding == crowding.max()).tolist())
        candidates = np.flatnonzero(free & (landmass == best_landmass))
        gaps = nearest[candidates]
        # first homeland on an empty map has infinite gap everywhere: choose at random
        best = candidates[gaps == gaps.max()].tolist()
        choice = int(rng.choice(best))
        homes[people.id] = choice
        place(choice)
    return homes


def generate_peoples(
    count: int, existing: tuple[People, ...], rng: random.Random
) -> tuple[People, ...]:
    """``count`` new generated peoples with unique ids/names and varied traits."""
    ids = {p.id for p in existing}
    names = {p.name.lower() for p in existing}
    made: list[People] = []
    attempts = 0
    while len(made) < count:
        attempts += 1
        if attempts > 1000 + 100 * count:
            msg = "could not generate enough unique people names"
            raise ProjectError(msg)
        name = _make_name(rng)
        slug = name.lower()
        if slug in names or slug in ids:
            continue
        names.add(slug)
        ids.add(slug)
        hue = (len(existing) + len(made)) * 0.618033988749895 % 1.0
        r, g, b = colorsys.hsv_to_rgb(hue, 0.55, 0.85)
        low, high = _TRAIT_RANGE
        made.append(
            People(
                id=slug,
                name=name,
                color=f"#{round(r * 255):02x}{round(g * 255):02x}{round(b * 255):02x}",
                aggression=round(rng.uniform(low, high), 2),
                expansionism=round(rng.uniform(low, high), 2),
                diplomacy=round(rng.uniform(low, high), 2),
                origin="generated",
            )
        )
    return tuple(made)


def _make_name(rng: random.Random) -> str:
    middle = rng.choice(_MIDDLE) if rng.random() < 0.5 else ""
    return rng.choice(_ONSET) + middle + rng.choice(_ENDING)
