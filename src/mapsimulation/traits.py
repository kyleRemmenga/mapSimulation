"""Personality archetypes: coherent trait sets for generated peoples, and labels for any people.

An archetype is a typical value for each axis in ``model.TRAIT_FIELDS`` (same order). Generated
peoples start from a randomly chosen archetype plus jitter, so a random people reads as "a
seafaring merchant league" rather than seven unrelated numbers. ``temperament`` names the
archetype a people is closest to, for display; it is derived from the traits, never stored.
"""

import math
import random
from collections.abc import Mapping

from mapsimulation.model import TRAIT_FIELDS

# belligerence, martial, ambition, seafaring, sociability, mercantilism, honor, cohesion
ARCHETYPES: dict[str, tuple[float, ...]] = {
    "Warrior clans": (0.85, 0.85, 0.60, 0.20, 0.30, 0.20, 0.60, 0.45),
    "Merchant republic": (0.20, 0.30, 0.50, 0.50, 0.70, 0.90, 0.50, 0.40),
    "Seafaring traders": (0.30, 0.40, 0.70, 0.95, 0.60, 0.80, 0.50, 0.50),
    "Isolationist highlanders": (0.30, 0.60, 0.15, 0.10, 0.20, 0.30, 0.80, 0.85),
    "Zealous crusaders": (0.75, 0.65, 0.80, 0.30, 0.15, 0.20, 0.60, 0.75),
    "Steppe raiders": (0.80, 0.70, 0.80, 0.20, 0.35, 0.40, 0.20, 0.30),
    "Diplomatic league": (0.15, 0.30, 0.40, 0.40, 0.95, 0.70, 0.85, 0.60),
    "Frontier settlers": (0.40, 0.40, 0.90, 0.50, 0.50, 0.50, 0.50, 0.35),
}
TRAIT_JITTER = 0.12  # standard deviation of the random spread around an archetype
_LOW, _HIGH = 0.05, 0.95


def roll_traits(rng: random.Random) -> dict[str, float]:
    """Traits for a new generated people: a random archetype with seeded jitter."""
    name = rng.choice(sorted(ARCHETYPES))
    return {
        field: round(min(_HIGH, max(_LOW, rng.normalvariate(centre, TRAIT_JITTER))), 2)
        for field, centre in zip(TRAIT_FIELDS, ARCHETYPES[name], strict=True)
    }


def temperament(traits: Mapping[str, float]) -> str:
    """Name of the archetype closest (Euclidean) to ``traits``; ties go to the first by name."""
    vector = [traits[field] for field in TRAIT_FIELDS]
    return min(
        sorted(ARCHETYPES),
        key=lambda name: math.dist(vector, ARCHETYPES[name]),
    )
