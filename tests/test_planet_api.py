"""The planet routes (``/api/planets``) and the saved planet file."""

import json
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

import numpy as np
import pytest
from fastapi.testclient import TestClient

from cartulary.api.app import create_app
from cartulary.mapgen import Template
from cartulary.planet.service import (
    PLANET_FILE,
    PlanetConfig,
    build_planet,
    load_planet,
    save_planet,
    simulate_planet,
)
from cartulary.project import ProjectError

SMALL: dict[str, Any] = {
    "slug": "gaia",
    "name": "Gaia",
    "template": "continent",
    "seed": 3,
    "frequency": 10,
    "target_cells_per_region": 12,
    "peoples": 4,
    "end_year": 400.0,
}


@pytest.fixture
def client(tmp_path: Path) -> Iterator[TestClient]:
    with TestClient(create_app(tmp_path / "worlds")) as c:
        yield c


def make(client: TestClient, **fields: Any) -> dict[str, Any]:
    response = client.post("/api/planets", json={**SMALL, **fields})
    assert response.status_code == 201, response.text
    body: dict[str, Any] = response.json()
    return body


def decode(rle: list[list[int]], total: int) -> np.ndarray:
    out = np.empty(total, dtype=np.int64)
    at = 0
    for value, count in rle:
        out[at : at + count] = value
        at += count
    assert at == total
    return out


# ---- the routes -------------------------------------------------------------------------------


def test_a_planet_is_made_listed_and_described(client: TestClient) -> None:
    assert client.get("/api/planets").json() == {"planets": []}
    body = make(client)
    assert body["slug"] == "gaia"
    assert body["cells"] == 10 * 10**2 + 2
    assert body["region_count"] > 3
    assert body["event_count"] > 10
    assert len(body["peoples"]) >= 4
    assert body["config"]["frequency"] == 10
    listed = client.get("/api/planets").json()["planets"]
    assert [p["slug"] for p in listed] == ["gaia"]
    assert listed[0]["template"] == "continent"
    assert client.get("/api/planets/gaia").json()["region_count"] == body["region_count"]


def test_the_globe_holds_one_terrain_and_one_region_per_raster_pixel(client: TestClient) -> None:
    body = make(client)
    globe = client.get("/api/planets/gaia/globe").json()
    total = globe["width"] * globe["height"]
    regions = decode(globe["region_rle"], total)
    terrain = decode(globe["terrain_rle"], total)
    assert globe["legend"][0] == "water"
    assert set(np.unique(terrain).tolist()) <= set(range(len(globe["legend"])))
    assert regions.max() < body["region_count"]
    assert ((regions >= 0) <= (terrain != 0)).all()  # (a pixel with a region is never water)
    assert len(globe["regions"]) == body["region_count"]
    for region in globe["regions"]:
        assert -90 <= region["lat"] <= 90
        assert -180 <= region["lon"] <= 180
        assert region["id"] not in region["neighbors"]
    ids = {r["id"] for r in globe["regions"]}
    assert all(set(r["neighbors"]) <= ids for r in globe["regions"])


def test_the_state_follows_the_timeline_and_clamps_to_the_span(client: TestClient) -> None:
    body = make(client)
    start = client.get("/api/planets/gaia/state?time=0").json()
    end = client.get("/api/planets/gaia/state").json()
    assert len(start["owners"]) == len(end["owners"]) == body["region_count"]
    assert end["time"] == 400.0

    def claimed(world: dict[str, Any]) -> int:
        return sum(o is not None for o in world["owners"])

    assert claimed(end) > claimed(start) >= 1
    assert client.get("/api/planets/gaia/state?time=99999").json()["time"] == 400.0
    assert client.get("/api/planets/gaia/state?time=-99999").json()["time"] == 0.0
    for pid, who in end["peoples"].items():
        assert pid
        assert {"name", "color", "alive", "population", "regions"} <= set(who)
    assert {"wars", "alliances", "trade", "vassals", "ruined", "places"} <= set(end)
    for places in end["places"].values():
        assert all({"id", "name", "kind", "fell"} <= set(p) for p in places)


def test_the_events_are_listed_with_their_text(client: TestClient) -> None:
    body = make(client)
    events = client.get("/api/planets/gaia/events").json()
    assert events["total"] == body["event_count"]
    assert events["events"]
    assert all(
        {"id", "time", "kind", "actors", "region", "text"} <= set(e) for e in events["events"]
    )
    assert all(e["kind"] not in ("succession", "note") for e in events["events"])
    assert [e["time"] for e in events["events"]] == sorted(e["time"] for e in events["events"])


def test_the_same_settings_always_make_the_same_planet(client: TestClient) -> None:
    make(client)
    make(client, slug="twin")
    a = client.get("/api/planets/gaia/events").json()
    b = client.get("/api/planets/twin/events").json()
    assert a["events"] == b["events"]
    assert (
        client.get("/api/planets/gaia/globe").json() == client.get("/api/planets/twin/globe").json()
    )


def test_a_planet_can_be_deleted_only_when_confirmed(client: TestClient) -> None:
    make(client)
    assert client.delete("/api/planets/gaia").status_code == 400
    assert client.delete("/api/planets/gaia?confirm=nope").status_code == 400
    assert client.get("/api/planets/gaia").status_code == 200
    assert client.delete("/api/planets/gaia?confirm=gaia").status_code == 204
    assert client.get("/api/planets/gaia").status_code == 404
    assert client.delete("/api/planets/gaia?confirm=gaia").status_code == 404


@pytest.mark.parametrize(
    "bad",
    [
        {"slug": "Bad Slug"},
        {"slug": "../escape"},
        {"name": ""},
        {"frequency": 3},
        {"frequency": 500},
        {"peoples": 0},
        {"peoples": 99},
        {"template": "lava"},
        {"seed": -1},
        {"end_year": float("inf")},
        {"target_cells_per_region": 1},
    ],
)
def test_bad_planet_settings_are_refused_without_echoing_input(
    client: TestClient, bad: dict[str, Any]
) -> None:
    response = client.post(
        "/api/planets",
        content=json.dumps({**SMALL, **bad}).replace("Infinity", "1e999"),
        headers={"Content-Type": "application/json"},
    )
    assert response.status_code in (400, 422)
    assert "Traceback" not in response.text
    assert not (client.app.state.store.root / ".planets" / "gaia").exists()  # type: ignore[attr-defined]


def test_unknown_and_duplicate_planets_and_the_span_limit(client: TestClient) -> None:
    assert client.get("/api/planets/nope").status_code == 404
    assert client.get("/api/planets/nope/globe").status_code == 404
    assert client.get("/api/planets/nope/state").status_code == 404
    assert client.get("/api/planets/nope/events").status_code == 404
    make(client)
    assert client.post("/api/planets", json=SMALL).status_code == 409
    assert (
        client.post("/api/planets", json={**SMALL, "slug": "long", "end_year": 9000.0}).status_code
        == 400
    )
    assert client.get("/api/planets/Not_A_Slug").status_code == 422


def test_the_planets_folder_appears_only_once_a_planet_is_saved(
    client: TestClient, tmp_path: Path
) -> None:
    worlds = tmp_path / "worlds"
    assert client.get("/api/planets").json() == {"planets": []}
    assert not (worlds / ".planets").exists()
    make(client)
    assert (worlds / ".planets" / "gaia" / PLANET_FILE).is_file()


def test_a_preview_shows_the_terrain_without_making_a_planet(
    client: TestClient, tmp_path: Path
) -> None:
    settings = {"template": "islands", "seed": 5, "frequency": 10, "target_cells_per_region": 12}
    first = client.post("/api/planets/preview", json=settings)
    assert first.status_code == 200, first.text
    body = first.json()
    total = body["width"] * body["height"]
    assert decode(body["terrain_rle"], total).max() < len(body["legend"])
    assert decode(body["region_rle"], total).max() < body["region_count"]
    assert body["cells"] == 10 * 10**2 + 2
    assert 0 < body["land_cells"] < body["cells"]
    assert body["landmasses"] >= 2  # (an islands world)
    assert client.post("/api/planets/preview", json=settings).json() == body  # repeatable
    other = client.post("/api/planets/preview", json={**settings, "seed": 6}).json()
    assert other["terrain_rle"] != body["terrain_rle"]
    assert not (tmp_path / "worlds" / ".planets").exists()  # nothing was saved
    assert client.get("/api/planets").json() == {"planets": []}


def test_a_preview_matches_the_planet_made_from_the_same_settings(client: TestClient) -> None:
    settings = {"template": "continent", "seed": 3, "frequency": 10, "target_cells_per_region": 12}
    preview = client.post("/api/planets/preview", json=settings).json()
    made = make(client, **settings)
    assert (preview["cells"], preview["land_cells"], preview["region_count"]) == (
        made["cells"],
        made["land_cells"],
        made["region_count"],
    )


@pytest.mark.parametrize(
    "bad",
    [
        {"frequency": 3},
        {"frequency": 99},
        {"seed": -1},
        {"template": "lava"},
        {"target_cells_per_region": 1},
    ],
)
def test_a_bad_preview_is_refused(client: TestClient, bad: dict[str, Any]) -> None:
    assert client.post("/api/planets/preview", json=bad).status_code in (400, 422)


def test_planets_and_flat_projects_keep_to_themselves(client: TestClient) -> None:
    before = client.get("/api/projects").json()
    make(client)
    assert client.get("/api/projects").json() == before
    for slug in (".planets", "planets", "a/../b"):
        refused = client.post("/api/projects", data={"slug": slug, "name": "X"})
        assert refused.status_code in (400, 404, 422)
        assert client.get(f"/api/planets/{slug}").status_code in (404, 422)
    page = client.get("/planet.html")
    assert page.status_code == 200
    assert "<title>Cartulary: planets</title>" in page.text
    assert client.get("/planet.js").status_code == 200
    assert client.get("/planet_lib.js").status_code == 200


def test_an_unreadable_planet_is_still_listed_so_it_can_be_deleted(
    client: TestClient, tmp_path: Path
) -> None:
    make(client)
    (tmp_path / "worlds" / ".planets" / "gaia" / PLANET_FILE).write_text("{ not json")
    listed = client.get("/api/planets").json()["planets"]
    assert [(p["slug"], p["broken"]) for p in listed] == [("gaia", True)]
    assert client.get("/api/planets/gaia").status_code == 400
    assert client.delete("/api/planets/gaia?confirm=gaia").status_code == 204
    assert client.get("/api/planets").json() == {"planets": []}


def test_a_history_that_does_not_replay_is_an_error_not_a_crash(
    client: TestClient, tmp_path: Path
) -> None:
    make(client)
    path = tmp_path / "worlds" / ".planets" / "gaia" / PLANET_FILE
    document = json.loads(path.read_text())
    document["events"] = [e for e in document["events"] if e["kind"] != "founding"]
    path.write_text(json.dumps(document))
    assert client.get("/api/planets/gaia/state?time=100").status_code == 400


def test_a_planet_whose_regions_changed_is_refused_rather_than_misread(tmp_path: Path) -> None:
    save_planet(simulate_planet(config()), tmp_path / "p")
    path = tmp_path / "p" / PLANET_FILE
    document = json.loads(path.read_text())
    document["layout"] = "0000000000000000"
    path.write_text(json.dumps(document))
    with pytest.raises(ProjectError, match="different version"):
        load_planet(tmp_path / "p")


def test_the_saved_planet_is_not_larger_than_a_file_we_could_load(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("cartulary.planet.service.MAX_JSON_BYTES", 100)
    with pytest.raises(ProjectError, match="too large"):
        save_planet(simulate_planet(config()), tmp_path / "p")


# ---- the saved file ---------------------------------------------------------------------------


def config(
    template: Template = Template.CONTINENT,
    seed: int = 0,
    start_year: float = 0.0,
    end_year: float = 300.0,
) -> PlanetConfig:
    return PlanetConfig(
        name="Gaia",
        template=template,
        seed=seed,
        frequency=8,
        target_cells_per_region=12,
        peoples=3,
        start_year=start_year,
        end_year=end_year,
    )


def test_a_saved_planet_loads_back_to_the_same_world(tmp_path: Path) -> None:
    planet = simulate_planet(config(seed=2))
    save_planet(planet, tmp_path / "p")
    again = load_planet(tmp_path / "p")
    assert again.config == planet.config
    assert again.events == planet.events
    assert again.map.fingerprint() == planet.map.fingerprint()
    assert again.state_at(300.0).snapshot() == planet.state_at(300.0).snapshot()
    assert [p.id for p in again.all_peoples()] == [p.id for p in planet.all_peoples()]


def _drop_config(d: dict[str, Any]) -> None:
    d.pop("config")


def _wrong_version(d: dict[str, Any]) -> None:
    d["schema_version"] = 99


def _tiny_frequency(d: dict[str, Any]) -> None:
    d["config"]["frequency"] = 1


def _events_not_a_list(d: dict[str, Any]) -> None:
    d["events"] = "nope"


def _half_an_event(d: dict[str, Any]) -> None:
    d["events"].append({"kind": "founding"})


@pytest.mark.parametrize(
    "damage",
    [_drop_config, _wrong_version, _tiny_frequency, _events_not_a_list, _half_an_event],
)
def test_a_damaged_planet_file_is_refused_politely(
    tmp_path: Path, damage: Callable[[dict[str, Any]], None]
) -> None:
    save_planet(simulate_planet(config()), tmp_path / "p")
    path = tmp_path / "p" / PLANET_FILE
    document = json.loads(path.read_text())
    damage(document)
    path.write_text(json.dumps(document))
    with pytest.raises(ProjectError, match=r"could not be read|unsupported"):
        load_planet(tmp_path / "p")
    path.write_text("{ not json")
    with pytest.raises(ProjectError):
        load_planet(tmp_path / "p")
    with pytest.raises(ProjectError):
        load_planet(tmp_path / "missing")


def test_the_span_and_the_years_are_checked() -> None:
    with pytest.raises(ProjectError, match="before the start"):
        build_planet(config(start_year=10.0, end_year=5.0))
    with pytest.raises(ProjectError, match="limited to"):
        build_planet(config(end_year=9000.0))
    assert build_planet(config(template=Template.ISLANDS)).map.regions
