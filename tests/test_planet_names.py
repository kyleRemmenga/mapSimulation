"""Planet region names: generated, DM-editable, anchored to place, and never part of the history."""

from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from cartulary.api.app import create_app
from cartulary.planet.names import PlanetRegionName, generate_names, resolve_region
from cartulary.planet.service import (
    PlanetConfig,
    build_planet,
    generated_peoples,
    load_planet,
    save_planet,
    simulate_planet,
)
from cartulary.project import ProjectError

CONFIG = PlanetConfig(
    name="Names",
    seed=5,
    frequency=10,
    target_cells_per_region=12,
    peoples=generated_peoples(3, 5),
    end_year=200.0,
)


def test_generated_names_are_deterministic_and_unique() -> None:
    pm = build_planet(CONFIG).map
    names = generate_names(pm, 5)
    assert names == generate_names(pm, 5)
    assert len(names) == len(pm.regions)
    assert len(set(names)) == len(names)
    assert names != generate_names(pm, 6)


def test_a_planets_names_default_to_generated_ones() -> None:
    planet = build_planet(CONFIG)
    assert planet.region_names() == generate_names(planet.map, 5)


def test_renaming_follows_the_place_and_resets() -> None:
    planet = build_planet(CONFIG)
    renamed = planet.rename_region(2, "Kingsmere")
    assert renamed.region_names()[2] == "Kingsmere"
    assert renamed.region_names()[1] == planet.region_names()[1]
    again = renamed.rename_region(2, "Queensmere")
    assert len(again.config.region_names) == 1
    assert again.region_names()[2] == "Queensmere"
    assert again.rename_region(2, None).region_names() == planet.region_names()


def test_a_name_survives_a_new_region_size_by_position() -> None:
    planet = build_planet(CONFIG).rename_region(0, "Anchor")
    finer = build_planet(replace(planet.config, target_cells_per_region=6, peoples=planet.peoples))
    assert resolve_region(finer.map, planet.config.region_names[0]) is not None
    assert "Anchor" in finer.region_names()


def test_a_name_on_sea_names_nothing() -> None:
    planet = build_planet(CONFIG)
    cell = int((planet.map.labels < 0).nonzero()[0][0])
    lost = PlanetRegionName(
        round(float(planet.sphere.latitude[cell]), 6),
        round(float(planet.sphere.longitude[cell]), 6),
        "Drowned",
    )
    assert resolve_region(planet.map, lost) is None
    held = build_planet(replace(CONFIG, region_names=(lost,)))
    assert "Drowned" not in held.region_names()
    assert held.orphaned_region_names() == (lost,)


def test_unknown_regions_and_bad_names_are_refused() -> None:
    planet = build_planet(CONFIG)
    with pytest.raises(ProjectError):
        planet.rename_region(10_000, "Nowhere")
    with pytest.raises(ProjectError):
        planet.rename_region(0, "x" * 500)


def test_names_never_change_the_history(tmp_path: Path) -> None:
    plain = simulate_planet(CONFIG)
    named = plain.rename_region(1, "Elsewhere")
    assert named.events == plain.events
    save_planet(named, tmp_path / "p")
    loaded = load_planet(tmp_path / "p")
    assert loaded.config.region_names == named.config.region_names
    assert loaded.region_names()[1] == "Elsewhere"


SMALL: dict[str, Any] = {
    "slug": "gaia",
    "name": "Gaia",
    "seed": 3,
    "frequency": 10,
    "target_cells_per_region": 12,
    "peoples": 3,
    "end_year": 200.0,
}


def test_the_name_route_renames_without_changing_events(tmp_path: Path) -> None:
    with TestClient(create_app(tmp_path / "worlds")) as client:
        assert client.post("/api/planets", json=SMALL).status_code == 201
        before = client.get("/api/planets/gaia/events").json()
        globe = client.get("/api/planets/gaia/globe").json()
        assert all(r["name"] for r in globe["regions"])
        response = client.put("/api/planets/gaia/regions/1/name", json={"name": "  Kingsmere "})
        assert response.status_code == 200, response.text
        renamed = client.get("/api/planets/gaia/globe").json()
        assert renamed["regions"][1]["name"] == "Kingsmere"
        assert client.get("/api/planets/gaia/events").json() == before
        reset = client.put("/api/planets/gaia/regions/1/name", json={"name": ""})
        assert reset.status_code == 200
        again = client.get("/api/planets/gaia/globe").json()
        assert again["regions"][1]["name"] == globe["regions"][1]["name"]
        missing = client.put("/api/planets/gaia/regions/9999/name", json={"name": "X"})
        assert missing.status_code == 400
        assert client.put("/api/planets/nope/regions/1/name", json={"name": "X"}).status_code == 404


def test_names_survive_a_settings_change(tmp_path: Path) -> None:
    with TestClient(create_app(tmp_path / "worlds")) as client:
        assert client.post("/api/planets", json=SMALL).status_code == 201
        client.put("/api/planets/gaia/regions/1/name", json={"name": "Kingsmere"})
        config = client.get("/api/planets/gaia").json()["config"]
        body = {k: v for k, v in config.items() if k not in ("region_names", "sim")}
        body["end_year"] = 150.0
        response = client.put("/api/planets/gaia", json=body)
        assert response.status_code == 200, response.text
        assert client.get("/api/planets/gaia/globe").json()["regions"][1]["name"] == "Kingsmere"
