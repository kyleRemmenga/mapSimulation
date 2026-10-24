"""Template catalogue: the original maps never change, each template keeps its character."""

import hashlib
import re
from pathlib import Path

import numpy as np
import pytest
from hypothesis import given, settings
from hypothesis import strategies as st
from numpy.typing import NDArray

from cartulary.mapgen import _PROFILES, Template, generate_terrain  # pyright: ignore[reportPrivateUsage]
from cartulary.mapgrid import Terrain
from cartulary.planet import build_planet_regions, make_sphere
from cartulary.planet.terrain import generate_planet_terrain
from cartulary.regions import build_regions

# sha256 prefixes of the original seven templates' maps (flat 64x48 seed 5; planet frequency 16
# seed 4). They must never change: the same inputs must keep making the same worlds.
OLD_TEMPLATE_DIGESTS = {
    "continent": ("5647720027da5a6f", "fa2e037de6aec398"),
    "islands": ("e9a23c057904f387", "b7643b1bfee57d22"),
    "mountainous": ("05ebf444d79e566b", "29cc50e710b7b00d"),
    "river_valley": ("1f4e88c485f81dad", "9b4ebda1be3435cf"),
    "archipelago": ("27b41fbb4ab18db2", "20a85d0e2bae6b95"),
    "wastes": ("6c3a220b44c0ea34", "568f64dd159c4839"),
    "tundra": ("e29044ca46ad0bb3", "dc4d5fbbe58d237a"),
}
TEMPLATES = list(Template)


def share(cells: NDArray[np.uint8], *terrains: Terrain) -> float:
    return float(np.isin(cells, [int(t) for t in terrains]).mean())


@pytest.mark.parametrize("name", sorted(OLD_TEMPLATE_DIGESTS))
def test_original_templates_keep_their_maps(name: str) -> None:
    flat, planet = OLD_TEMPLATE_DIGESTS[name]
    template = Template(name)
    cells = generate_terrain(template, 64, 48, 5).cells
    assert hashlib.sha256(cells.tobytes()).hexdigest()[:16] == flat
    sphere_cells = generate_planet_terrain(template, make_sphere(16), 4)
    assert hashlib.sha256(sphere_cells.tobytes()).hexdigest()[:16] == planet


@pytest.mark.parametrize("template", TEMPLATES)
@given(seed=st.integers(0, 2**31))
@settings(max_examples=6, deadline=None)
def test_land_share_follows_the_profile(template: Template, seed: int) -> None:
    cells = generate_terrain(template, 96, 96, seed).cells
    land = 1.0 - share(cells, Terrain.WATER)
    # the forced ocean border and the tidying of small islands cost part of the target
    assert 0.5 * _PROFILES[template].land < land <= _PROFILES[template].land + 0.05


@pytest.mark.parametrize("template", TEMPLATES)
def test_sea_links_stay_sane(template: Template) -> None:
    from cartulary.sea import compute_sea_gaps

    grid = generate_terrain(template, 128, 96, 3)
    regions = build_regions(grid, seed=3, target_cells_per_region=64)
    gaps = compute_sea_gaps(regions, 12, 40)
    n = len(regions.regions)
    assert len(gaps) <= n * (n - 1) // 2


@pytest.mark.parametrize("template", TEMPLATES)
def test_planet_land_share_and_regions_are_sane(template: Template) -> None:
    sphere = make_sphere(14)
    cells = generate_planet_terrain(template, sphere, 2)
    land = float((cells != Terrain.WATER).mean())
    assert abs(land - _PROFILES[template].land) < 0.15, template
    pm = build_planet_regions(sphere, cells, seed=2, target_cells_per_region=20)
    assert 1 <= len(pm.regions) <= 600


def test_new_templates_differ_in_character() -> None:
    def avg(template: Template, *terrains: Terrain) -> float:
        return float(
            np.mean(
                [share(generate_terrain(template, 96, 96, s).cells, *terrains) for s in range(4)]
            )
        )

    assert avg(Template.DRY_WORLD, Terrain.WATER) < avg(Template.CONTINENT, Terrain.WATER) - 0.2
    assert avg(Template.DESERT_WORLD, Terrain.DESERT) > 0.3
    assert avg(Template.ICE_WORLD, Terrain.SNOW) > avg(Template.TUNDRA, Terrain.SNOW)
    assert avg(Template.JUNGLE, Terrain.FOREST) > 0.2
    assert avg(Template.CRATERED, Terrain.FOREST) < 0.01


def test_every_front_end_lists_every_template() -> None:
    web = Path(__file__).parent.parent / "src" / "cartulary" / "web"
    every = {t.value for t in Template}
    for page in ("index.html", "planet.html"):
        text = (web / page).read_text()
        select = re.search(r'<select name="template">(.*?)</select>', text, re.S)
        assert select, page
        assert set(re.findall(r'value="(\w+)"', select.group(1))) == every, page
    setup = (web / "planet_setup.js").read_text()
    kinds = re.search(r"const KINDS = \[(.*?)\];", setup, re.S)
    assert kinds
    assert set(re.findall(r'\["(\w+)",', kinds.group(1))) == every
