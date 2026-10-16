"""Personality archetypes: generated peoples are coherent, and temperament names them."""

import random

import pytest

from mapsimulation.model import TRAIT_FIELDS, People
from mapsimulation.sim.setup import generate_peoples
from mapsimulation.traits import ARCHETYPES, TRAIT_JITTER, roll_traits, temperament


def traits_of(people: People) -> dict[str, float]:
    return {field: getattr(people, field) for field in TRAIT_FIELDS}


def test_every_archetype_has_one_value_per_axis_in_range() -> None:
    assert len(ARCHETYPES) >= 8
    for name, vector in ARCHETYPES.items():
        assert len(vector) == len(TRAIT_FIELDS), name
        assert all(0.0 <= v <= 1.0 for v in vector), name


@pytest.mark.parametrize("name", sorted(ARCHETYPES))
def test_an_archetype_is_its_own_temperament(name: str) -> None:
    exact = dict(zip(TRAIT_FIELDS, ARCHETYPES[name], strict=True))
    assert temperament(exact) == name


def test_archetypes_are_distinct_enough_to_tell_apart() -> None:
    import math

    names = sorted(ARCHETYPES)
    for i, a in enumerate(names):
        for b in names[i + 1 :]:
            assert math.dist(ARCHETYPES[a], ARCHETYPES[b]) > 2 * TRAIT_JITTER, (a, b)


def test_rolled_traits_are_deterministic_bounded_and_complete() -> None:
    assert roll_traits(random.Random(3)) == roll_traits(random.Random(3))
    for seed in range(200):
        rolled = roll_traits(random.Random(seed))
        assert set(rolled) == set(TRAIT_FIELDS)
        assert all(0.05 <= v <= 0.95 for v in rolled.values())


def test_generated_peoples_are_varied_and_mostly_match_an_archetype() -> None:
    made = generate_peoples(60, (), random.Random(11))
    labels = [temperament(traits_of(p)) for p in made]
    assert len(set(labels)) >= 6  # a mix of temperaments, not one blur
    # no archetype swamps the roster
    assert max(labels.count(label) for label in set(labels)) < 0.4 * len(made)


def test_generated_traits_are_coherent_not_independent() -> None:
    """Traits within one people correlate through its archetype (warlike peoples are martial)."""
    import statistics

    made = generate_peoples(200, (), random.Random(5))
    belligerence = [p.belligerence for p in made]
    martial = [p.martial for p in made]
    assert statistics.correlation(belligerence, martial) > 0.4
