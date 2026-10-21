import hashlib
import os
import subprocess
import sys

import numpy as np
import pytest
from hypothesis import given, settings
from hypothesis import strategies as st
from numpy.typing import NDArray

from mapsimulation.mapgen import (
    MAX_DIMENSION,
    MIN_DIMENSION,
    Template,
    generate_terrain,
    grid_to_png,
)
from mapsimulation.mapgrid import Terrain, grid_from_image_bytes
from mapsimulation.regions import MAX_REGIONS, build_regions

TEMPLATES = list(Template)
sizes = st.integers(MIN_DIMENSION, 96)


def share(cells: NDArray[np.uint8], *terrains: Terrain) -> float:
    return float(np.isin(cells, [int(t) for t in terrains]).mean())


@pytest.mark.parametrize("template", TEMPLATES)
def test_same_inputs_give_the_same_grid(template: Template) -> None:
    assert generate_terrain(template, 64, 48, 5) == generate_terrain(template, 64, 48, 5)


@pytest.mark.parametrize("template", TEMPLATES)
def test_different_seeds_give_different_grids(template: Template) -> None:
    assert generate_terrain(template, 64, 48, 1) != generate_terrain(template, 64, 48, 2)


@pytest.mark.parametrize("template", TEMPLATES)
@given(width=sizes, height=sizes, seed=st.integers(0, 2**63 - 1))
@settings(max_examples=15, deadline=None)
def test_grids_are_valid_surrounded_by_sea_and_have_land(
    template: Template, width: int, height: int, seed: int
) -> None:
    grid = generate_terrain(template, width, height, seed)
    assert (grid.width, grid.height) == (width, height)
    cells = grid.cells
    assert share(cells, Terrain.WATER) < 1.0
    border = np.concatenate([cells[0], cells[-1], cells[:, 0], cells[:, -1]])
    assert (border == Terrain.WATER).all()


@pytest.mark.parametrize("template", TEMPLATES)
def test_regions_build_with_a_sane_number_of_landmasses(template: Template) -> None:
    for seed in range(5):
        grid = generate_terrain(template, 128, 96, seed)
        regions = build_regions(grid, seed=seed, target_cells_per_region=64)
        assert 1 <= len(regions.regions) < MAX_REGIONS
        assert len({r.landmass for r in regions.regions}) <= 16


def test_templates_have_their_character() -> None:
    def avg(template: Template, *terrains: Terrain) -> float:
        return float(
            np.mean(
                [share(generate_terrain(template, 96, 96, s).cells, *terrains) for s in range(6)]
            )
        )

    land = [t for t in Terrain if t is not Terrain.WATER]
    assert avg(Template.MOUNTAINOUS, Terrain.MOUNTAIN, Terrain.SNOW) > 2 * avg(
        Template.CONTINENT, Terrain.MOUNTAIN, Terrain.SNOW
    )
    assert avg(Template.ISLANDS, *land) < avg(Template.RIVER_VALLEY, *land)

    def landmasses(template: Template) -> float:
        counts = [
            len(
                {
                    r.landmass
                    for r in build_regions(
                        generate_terrain(template, 96, 96, s), seed=s, target_cells_per_region=64
                    ).regions
                }
            )
            for s in range(6)
        ]
        return float(np.mean(counts))

    assert landmasses(Template.ISLANDS) > landmasses(Template.CONTINENT)


def test_river_valley_contains_inland_water() -> None:
    def inland_water(grid_cells: NDArray[np.uint8]) -> int:
        inner = grid_cells[4:-4, 4:-4]
        return int((inner == Terrain.WATER).sum())

    assert inland_water(generate_terrain(Template.RIVER_VALLEY, 96, 96, 3).cells) > 0


@pytest.mark.parametrize("template", TEMPLATES)
def test_png_round_trips_to_the_same_grid(template: Template) -> None:
    grid = generate_terrain(template, 80, 60, 9)
    assert grid_from_image_bytes(grid_to_png(grid), max_dimension=256) == grid


@pytest.mark.parametrize(
    ("width", "height"), [(MIN_DIMENSION - 1, 32), (32, MAX_DIMENSION + 1), (0, 0)]
)
def test_out_of_range_sizes_are_rejected(width: int, height: int) -> None:
    with pytest.raises(ValueError, match="between"):
        generate_terrain(Template.CONTINENT, width, height, 1)


def test_largest_size_is_fast_enough() -> None:
    grid = generate_terrain(Template.RIVER_VALLEY, MAX_DIMENSION, MAX_DIMENSION, 1)
    assert grid.width == MAX_DIMENSION


def test_generation_is_independent_of_hash_randomization() -> None:
    code = (
        "import hashlib;"
        "from mapsimulation.mapgen import Template, generate_terrain;"
        "print(*[hashlib.sha256(generate_terrain(t, 64, 64, 3).cells.tobytes()).hexdigest()"
        " for t in Template])"
    )
    outs: set[str] = set()
    for hashseed in ("0", "1", "4242"):
        env = {**os.environ, "PYTHONHASHSEED": hashseed}
        out = subprocess.run(  # noqa: S603
            [sys.executable, "-c", code], capture_output=True, text=True, env=env, check=True
        )
        outs.add(out.stdout.strip())
    expected = " ".join(
        hashlib.sha256(generate_terrain(t, 64, 64, 3).cells.tobytes()).hexdigest() for t in Template
    )
    assert outs == {expected}


def test_the_newer_templates_have_their_character() -> None:
    def share(template: Template, *terrains: Terrain) -> float:
        cells = generate_terrain(template, 96, 96, 4).cells
        land = cells != Terrain.WATER
        return float(sum((cells == t).sum() for t in terrains) / land.sum())

    assert share(Template.WASTES, Terrain.DESERT) > 3 * share(Template.CONTINENT, Terrain.DESERT)
    assert share(Template.TUNDRA, Terrain.SNOW, Terrain.MOUNTAIN) > 2 * share(
        Template.CONTINENT, Terrain.SNOW, Terrain.MOUNTAIN
    )


def _enclosed_water(cells: NDArray[np.uint8]) -> int:
    """Water cells not connected (4-neighbour) to the border sea, i.e. lakes."""
    water = cells == Terrain.WATER
    sea = np.zeros_like(water)
    sea[0, 0] = True
    for _ in range(water.size):
        grown = sea.copy()
        grown[1:, :] |= sea[:-1, :]
        grown[:-1, :] |= sea[1:, :]
        grown[:, 1:] |= sea[:, :-1]
        grown[:, :-1] |= sea[:, 1:]
        grown &= water
        if (grown == sea).all():
            break
        sea = grown
    return int((water & ~sea).sum())


def test_continents_hold_lakes() -> None:
    grids = [generate_terrain(Template.CONTINENT, 128, 128, s).cells for s in range(6)]
    assert sum(_enclosed_water(g) > 0 for g in grids) >= 4


def test_lakes_are_enclosed_and_never_split_a_landmass() -> None:
    from mapsimulation.mapgen import _add_lakes, _components, fbm  # pyright: ignore[reportPrivateUsage]

    rng = np.random.default_rng(1)
    land = np.zeros((64, 64), dtype=np.bool_)
    land[8:56, 8:56] = True
    out = _add_lakes(land, fbm(rng, 64, 64, 4), 3)
    lake = land & ~out
    assert lake.any()
    assert len(_components(out)[1]) == 1
    cells = np.where(out, int(Terrain.PLAINS), int(Terrain.WATER)).astype(np.uint8)
    assert _enclosed_water(cells) == int(lake.sum())


def test_rugged_coasts_are_longer_than_smooth_ones(monkeypatch: pytest.MonkeyPatch) -> None:
    from dataclasses import replace

    from mapsimulation import mapgen

    def coast_cells(cells: NDArray[np.uint8]) -> int:
        land = cells != Terrain.WATER
        return int((land[:, 1:] != land[:, :-1]).sum() + (land[1:, :] != land[:-1, :]).sum())

    for template in (Template.CONTINENT, Template.TUNDRA):
        rugged = coast_cells(generate_terrain(template, 128, 128, 2).cells)
        profile = mapgen._PROFILES[template]  # pyright: ignore[reportPrivateUsage]
        smooth_profile = replace(profile, coast=0.0, lakes=0)
        with monkeypatch.context() as m:
            m.setitem(mapgen._PROFILES, template, smooth_profile)  # pyright: ignore[reportPrivateUsage]
            smooth = coast_cells(generate_terrain(template, 128, 128, 2).cells)
        assert rugged > 1.05 * smooth


@pytest.mark.parametrize("template", TEMPLATES)
def test_lakes_and_coasts_keep_landmasses_within_the_cap(template: Template) -> None:
    from mapsimulation.mapgen import _components  # pyright: ignore[reportPrivateUsage]

    for seed in range(4):
        land = generate_terrain(template, 96, 96, seed).cells != Terrain.WATER
        assert len(_components(land)[1]) <= 16
