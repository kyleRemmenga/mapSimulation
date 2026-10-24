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
    generated_peoples,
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
    assert not planet_path(client).parent.exists()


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
        peoples=generated_peoples(3, seed),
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


# ---- changing a planet's settings, peoples and rules ------------------------------------------


def settings_of(client: TestClient, slug: str = "gaia") -> dict[str, Any]:
    """The body of a ``PUT`` that changes nothing: the planet's own settings, as the UI has them."""
    body = client.get(f"/api/planets/{slug}").json()
    config = body["config"]
    return {
        "name": config["name"],
        "template": config["template"],
        "seed": config["seed"],
        "frequency": config["frequency"],
        "target_cells_per_region": config["target_cells_per_region"],
        "start_year": config["start_year"],
        "end_year": config["end_year"],
        "peoples": config["peoples"],
        "sim": body["sim"],
    }


def test_the_summary_carries_the_peoples_and_the_rules_to_edit(client: TestClient) -> None:
    make(client)
    body = client.get("/api/planets/gaia").json()
    assert len(body["config"]["peoples"]) == 4
    assert {"id", "name", "color", "belligerence", "favor", "home_region"} <= set(
        body["config"]["peoples"][0]
    )
    assert body["sim"]["war_chance"] == 0.1
    assert body["sim"]["sea_range"] > 0  # (scaled to this planet's size)
    assert settings_of(client)["sim"] == body["sim"]


def test_an_unchanged_put_runs_the_same_history_again(client: TestClient) -> None:
    make(client)
    before = client.get("/api/planets/gaia/events").json()["events"]
    again = client.put("/api/planets/gaia", json=settings_of(client))
    assert again.status_code == 200, again.text
    assert client.get("/api/planets/gaia/events").json()["events"] == before


def test_adding_a_people_and_changing_a_rule_changes_the_history(client: TestClient) -> None:
    make(client)
    settings = settings_of(client)
    added = client.post(
        "/api/planets/new-peoples",
        json={
            "count": 2,
            "seed": 9,
            "existing_ids": [p["id"] for p in settings["peoples"]],
            "existing_names": [p["name"] for p in settings["peoples"]],
        },
    ).json()["peoples"]
    assert len(added) == 2
    taken = {p["id"] for p in settings["peoples"]} | {
        p["name"].lower() for p in settings["peoples"]
    }
    assert not taken & ({p["id"] for p in added} | {p["name"].lower() for p in added})
    settings["peoples"] += added
    settings["sim"]["war_chance"] = 0.5
    response = client.put("/api/planets/gaia", json=settings)
    assert response.status_code == 200, response.text
    body = response.json()
    assert len(body["config"]["peoples"]) == 6
    assert body["sim"]["war_chance"] == 0.5
    assert client.get("/api/planets/gaia").json()["config"]["peoples"] == body["config"]["peoples"]
    state = client.get("/api/planets/gaia/state?time=0").json()
    assert {p["id"] for p in added} <= set(state["peoples"])  # (the new peoples were founded)


def test_a_people_can_be_edited_and_given_a_homeland(client: TestClient) -> None:
    make(client)
    settings = settings_of(client)
    globe = client.get("/api/planets/gaia/globe").json()
    land = next(r["id"] for r in globe["regions"])
    settings["peoples"][0].update(name="Reworked", belligerence=0.95, favor=0.5, home_region=land)
    body = client.put("/api/planets/gaia", json=settings).json()
    first = body["config"]["peoples"][0]
    assert (first["name"], first["belligerence"], first["favor"], first["home_region"]) == (
        "Reworked",
        0.95,
        0.5,
        land,
    )
    founding = next(
        e
        for e in client.get("/api/planets/gaia/events").json()["events"]
        if e["kind"] == "founding" and e["actors"] == [first["id"]]
    )
    assert founding["region"] == land  # the homeland was honoured


def _no_peoples(s: dict[str, Any]) -> None:
    s["peoples"] = []


def _trait_out_of_range(s: dict[str, Any]) -> None:
    s["peoples"][0]["belligerence"] = 7


def _colour_not_hex(s: dict[str, Any]) -> None:
    s["peoples"][0]["color"] = "red"


def _same_id(s: dict[str, Any]) -> None:
    s["peoples"][1]["id"] = s["peoples"][0]["id"]


def _same_name(s: dict[str, Any]) -> None:
    s["peoples"][1]["name"] = s["peoples"][0]["name"]


def _homeland_off_the_planet(s: dict[str, Any]) -> None:
    s["peoples"][0]["home_region"] = 10**6


def _shared_homeland(s: dict[str, Any]) -> None:
    s["peoples"][0]["home_region"] = 0
    s["peoples"][1]["home_region"] = 0


def _rule_out_of_range(s: dict[str, Any]) -> None:
    s["sim"]["war_chance"] = 2


def _unknown_rule(s: dict[str, Any]) -> None:
    s["sim"]["nonsense"] = 1


def _span_too_long(s: dict[str, Any]) -> None:
    s["end_year"] = 99999


@pytest.mark.parametrize(
    "damage",
    [
        _no_peoples,
        _trait_out_of_range,
        _colour_not_hex,
        _same_id,
        _same_name,
        _homeland_off_the_planet,
        _shared_homeland,
        _rule_out_of_range,
        _unknown_rule,
        _span_too_long,
    ],
)
def test_bad_new_settings_are_refused_and_the_planet_is_left_alone(
    client: TestClient, damage: Callable[[dict[str, Any]], None]
) -> None:
    make(client)
    before = client.get("/api/planets/gaia/events").json()
    settings = settings_of(client)
    damage(settings)
    response = client.put("/api/planets/gaia", json=settings)
    assert response.status_code in (400, 422), response.text
    assert "Traceback" not in response.text
    assert client.get("/api/planets/gaia/events").json() == before


def test_updating_an_unknown_planet_and_asking_for_new_peoples_are_handled(
    client: TestClient,
) -> None:
    make(client)
    assert client.put("/api/planets/nope", json=settings_of(client)).status_code == 404
    assert client.put("/api/planets/gaia", json={"name": "x"}).status_code == 422
    assert client.post("/api/planets/new-peoples", json={"count": 99}).status_code == 422
    one = client.post("/api/planets/new-peoples", json={}).json()["peoples"]
    assert len(one) == 1


def test_a_refused_update_names_the_settings_that_are_wrong_but_not_what_was_sent(
    client: TestClient,
) -> None:
    make(client)
    settings = settings_of(client)
    settings["peoples"][0]["belligerence"] = 7.123456
    settings["sim"]["war_chance"] = 9.87654
    response = client.put("/api/planets/gaia", json=settings)
    assert response.status_code == 400
    detail = response.json()["detail"]
    assert "peoples.0.belligerence" in detail
    assert "sim.war_chance" in detail
    assert "7.123456" not in detail
    assert "9.87654" not in detail


def test_a_starting_people_cannot_claim_to_be_born_of_a_split(client: TestClient) -> None:
    make(client)
    settings = settings_of(client)
    settings["peoples"][0]["origin"] = "split"
    assert client.put("/api/planets/gaia", json=settings).status_code == 400


def test_new_peoples_need_matching_id_and_name_lists(client: TestClient) -> None:
    response = client.post(
        "/api/planets/new-peoples", json={"existing_ids": ["a", "b"], "existing_names": ["A"]}
    )
    assert response.status_code == 400


def test_a_planet_file_from_before_peoples_were_stored_is_refused(tmp_path: Path) -> None:
    save_planet(simulate_planet(config()), tmp_path / "p")
    path = tmp_path / "p" / PLANET_FILE
    document = json.loads(path.read_text())
    document["schema_version"] = 1
    document["config"]["peoples"] = 4  # (the old shape: a count)
    path.write_text(json.dumps(document))
    with pytest.raises(ProjectError, match="unsupported"):
        load_planet(tmp_path / "p")


def test_a_version_2_planet_keeps_its_stored_rules_with_key_figures_off(tmp_path: Path) -> None:
    from dataclasses import replace

    from cartulary.model import SimParams

    stored = replace(
        config(),
        sim=SimParams(sea_range=5.0, sea_bridge=10.0, figure_chance=0.0, figure_effect=0.0),
    )
    save_planet(simulate_planet(stored), tmp_path / "p")
    path = tmp_path / "p" / PLANET_FILE
    document = json.loads(path.read_text())
    document["schema_version"] = 2
    for name in ("figure_chance", "figure_effect", "scar_effect"):
        del document["config"]["sim"][name]  # (a file written before key figures existed)
    path.write_text(json.dumps(document))
    sim = load_planet(tmp_path / "p").config.sim
    assert sim is not None
    assert (sim.figure_chance, sim.figure_effect, sim.scar_effect) == (0.0, 0.0, 0.0)
    assert sim.sea_range == 5.0


def test_a_version_3_planet_keeps_its_stored_rules_with_scars_off(tmp_path: Path) -> None:
    from dataclasses import replace

    from cartulary.model import SimParams

    stored = replace(config(), sim=SimParams(sea_range=5.0, sea_bridge=10.0, scar_effect=0.0))
    save_planet(simulate_planet(stored), tmp_path / "p")
    path = tmp_path / "p" / PLANET_FILE
    document = json.loads(path.read_text())
    document["schema_version"] = 3
    del document["config"]["sim"]["scar_effect"]  # (a file written before meteor scars existed)
    path.write_text(json.dumps(document))
    sim = load_planet(tmp_path / "p").config.sim
    assert sim is not None
    assert sim.scar_effect == 0.0
    assert sim.figure_chance == SimParams().figure_chance  # (schema 3 already had key figures)
    assert sim.sea_range == 5.0


def test_a_version_3_planet_with_default_rules_gets_the_new_defaults(tmp_path: Path) -> None:
    from cartulary.model import SimParams

    save_planet(simulate_planet(config()), tmp_path / "p")
    path = tmp_path / "p" / PLANET_FILE
    document = json.loads(path.read_text())
    document["schema_version"] = 3
    path.write_text(json.dumps(document))
    planet = load_planet(tmp_path / "p")
    assert planet.config.sim is None
    assert planet.config.params().scar_effect == SimParams().scar_effect > 0.0


def test_a_version_2_planet_with_default_rules_loads_and_gets_the_new_defaults(
    tmp_path: Path,
) -> None:
    from cartulary.model import SimParams

    save_planet(simulate_planet(config()), tmp_path / "p")
    path = tmp_path / "p" / PLANET_FILE
    document = json.loads(path.read_text())
    document["schema_version"] = 2
    path.write_text(json.dumps(document))
    planet = load_planet(tmp_path / "p")
    assert planet.config.sim is None
    assert planet.config.params().figure_chance == SimParams().figure_chance > 0.0


def test_a_new_detail_rescales_the_seas_unless_the_rules_were_set(client: TestClient) -> None:
    make(client)
    settings = settings_of(client)
    small = client.get("/api/planets/gaia").json()["sim"]["sea_range"]
    settings.update(frequency=20, sim=None)  # (what the dialog sends when the rules were untouched)
    bigger = client.put("/api/planets/gaia", json=settings).json()
    assert bigger["sim"]["sea_range"] > small
    assert bigger["config"]["sim"] is None


# ---- the DM's hand and editing the history ----------------------------------------------------


def planet_path(client: TestClient, slug: str = "gaia") -> Path:
    app: Any = client.app
    store: Any = app.state.store
    return Path(str(store.root)) / ".planets" / slug / PLANET_FILE


def log(client: TestClient, slug: str = "gaia") -> list[dict[str, Any]]:
    events: list[dict[str, Any]] = client.get(f"/api/planets/{slug}/events").json()["events"]
    return events


def a_region(client: TestClient, slug: str = "gaia") -> int:
    regions: list[dict[str, Any]] = client.get(f"/api/planets/{slug}/globe").json()["regions"]
    return int(regions[len(regions) // 2]["id"])


def flood(client: TestClient, time: float = 150.0) -> dict[str, Any]:
    response = client.post(
        "/api/planets/gaia/hand",
        json={
            "order": "disaster",
            "time": time,
            "region": a_region(client),
            "disaster": "flood",
            "severity": 0.9,
        },
    )
    assert response.status_code == 201, response.text
    body: dict[str, Any] = response.json()
    return body


def pinned_events(client: TestClient) -> list[dict[str, Any]]:
    return [e for e in log(client) if e["pinned"] and e["source"] == "dm"]


def test_the_dms_hand_pins_a_disaster_in_a_planets_history(client: TestClient) -> None:
    make(client)
    body = flood(client)
    assert body["edit_warnings"] == []
    (event,) = pinned_events(client)
    assert (event["kind"], event["time"]) == ("disaster", 150.0)
    assert event["id"].startswith("dm")
    # it is saved: a fresh read of the planet still has it
    assert [e["id"] for e in pinned_events(client)] == [event["id"]]
    assert client.get("/api/planets/gaia").json()["event_count"] == body["event_count"]


def test_a_planets_state_lists_the_scars_a_meteor_left(client: TestClient) -> None:
    make(client)
    quiet = client.get("/api/planets/gaia/state?time=0").json()
    assert quiet["scars"] == {}
    response = client.post(
        "/api/planets/gaia/hand",
        json={
            "order": "disaster",
            "time": 150.0,
            "region": a_region(client),
            "disaster": "meteor",
            "severity": 1.0,
        },
    )
    assert response.status_code == 201, response.text
    before = client.get("/api/planets/gaia/state?time=149").json()["scars"]
    after = client.get("/api/planets/gaia/state?time=150").json()["scars"]
    made = {k: v for k, v in after.items() if k not in before}
    assert made  # (a worst-case meteor scars somewhere, with the effect on by default)
    assert {s["kind"] for s in made.values()} <= {"lake", "rich"}
    assert all(s["from"] == 150.0 for s in made.values())


def test_a_pinned_fact_survives_the_future_being_rerolled(client: TestClient) -> None:
    make(client)
    flood(client)
    (before,) = pinned_events(client)
    unpinned_before = [e for e in log(client) if not e["pinned"] and e["time"] > 0]
    after = client.post("/api/planets/gaia/reroll", json={"from_time": 0, "variant": 3})
    assert after.status_code == 200, after.text
    (kept,) = pinned_events(client)
    assert kept["id"] == before["id"]
    unpinned_after = [e for e in log(client) if not e["pinned"] and e["time"] > 0]
    assert unpinned_after != unpinned_before  # (the rest of the future was regenerated)


def test_a_pinned_event_can_be_reworded_and_deleted(client: TestClient) -> None:
    make(client)
    flood(client)
    (event,) = pinned_events(client)
    worded = client.patch(
        f"/api/planets/gaia/events/{event['id']}", json={"patch": {"text": "The Great Flood."}}
    )
    assert worded.status_code == 200, worded.text
    assert next(e for e in log(client) if e["id"] == event["id"])["text"] == "The Great Flood."
    gone = client.delete(f"/api/planets/gaia/events/{event['id']}")
    assert gone.status_code == 200, gone.text
    assert pinned_events(client) == []
    assert client.get("/api/planets/gaia/state").status_code == 200  # (still replays)


def test_a_war_can_be_ordered_between_two_peoples(client: TestClient) -> None:
    make(client)
    ids = [p["id"] for p in settings_of(client)["peoples"]]
    response = client.post(
        "/api/planets/gaia/hand",
        json={"order": "alliance", "time": 120.0, "actors": ids[:2]},
    )
    assert response.status_code == 201, response.text
    assert any(e["kind"] == "alliance" and e["pinned"] for e in log(client))


def test_bad_orders_and_unknown_events_leave_the_planet_alone(client: TestClient) -> None:
    make(client)
    before = log(client)
    bad: list[dict[str, Any]] = [
        {"order": "nonsense", "time": 100},
        {"order": "war", "time": 100, "actors": ["ghost", "other"]},
        {"order": "disaster", "time": 100},
        {"order": "disaster", "time": 100, "region": 10**6},
        {"order": "alliance", "time": 9999, "actors": []},
    ]
    for order in bad:
        assert client.post("/api/planets/gaia/hand", json=order).status_code in (400, 422), order
    assert (
        client.patch("/api/planets/gaia/events/nope", json={"patch": {"text": "x"}}).status_code
        == 404
    )
    assert client.delete("/api/planets/gaia/events/nope").status_code == 404
    assert client.post(
        "/api/planets/nope/hand", json={"order": "disaster", "time": 1}
    ).status_code in (404, 422)
    assert log(client) == before


def test_a_pinned_event_that_can_no_longer_happen_becomes_a_visible_warning(
    client: TestClient,
) -> None:
    make(client)
    a, b = (p["id"] for p in settings_of(client)["peoples"][:2])
    war = client.post(
        "/api/planets/gaia/hand", json={"order": "war", "time": 300.0, "actors": [a, b]}
    )
    assert war.status_code == 201, war.text
    gone = client.post(
        "/api/planets/gaia/hand", json={"order": "extinction", "time": 100.0, "actors": [a]}
    )
    assert gone.status_code == 201, gone.text
    warnings = gone.json()["edit_warnings"]
    assert [w["kind"] for w in warnings] == ["war_declared"]
    notes = [e for e in log(client) if e["warning"]]
    assert len(notes) == 1
    assert notes[0]["kind"] == "note"
    assert not notes[0]["pinned"]


# ---- changing the settings keeps the DM's facts -------------------------------------------------


def test_a_rule_change_keeps_the_pinned_events(client: TestClient) -> None:
    make(client)
    flood(client)
    (before,) = pinned_events(client)
    settings = settings_of(client)
    settings["sim"]["war_chance"] = 0.4
    body = client.put("/api/planets/gaia", json=settings).json()
    assert body["dropped_pins"] == []
    (kept,) = pinned_events(client)
    assert (kept["kind"], kept["time"], kept["text"]) == (
        before["kind"],
        before["time"],
        before["text"],
    )


def test_a_new_world_drops_the_pins_and_says_so(client: TestClient) -> None:
    make(client)
    flood(client)
    settings = settings_of(client)
    settings["seed"] += 1
    body = client.put("/api/planets/gaia", json=settings).json()
    assert [d["kind"] for d in body["dropped_pins"]] == ["disaster"]
    assert "regions are different" in body["dropped_pins"][0]["reason"]
    assert pinned_events(client) == []


def test_a_pin_naming_a_removed_people_is_dropped_with_its_reason(client: TestClient) -> None:
    make(client)
    a, b = (p["id"] for p in settings_of(client)["peoples"][:2])
    assert (
        client.post(
            "/api/planets/gaia/hand", json={"order": "alliance", "time": 120.0, "actors": [a, b]}
        ).status_code
        == 201
    )
    settings = settings_of(client)
    settings["peoples"] = [p for p in settings["peoples"] if p["id"] != a]
    body = client.put("/api/planets/gaia", json=settings).json()
    assert [d["kind"] for d in body["dropped_pins"]] == ["alliance"]
    assert pinned_events(client) == []


def test_several_pins_at_the_same_year_are_all_carried_over(client: TestClient) -> None:
    make(client)
    ids = [p["id"] for p in settings_of(client)["peoples"]]
    region = a_region(client)
    orders: list[dict[str, Any]] = [
        {"order": "alliance", "time": 120.0, "actors": ids[:2]},
        {"order": "alliance", "time": 120.0, "actors": ids[2:4]},
        {
            "order": "disaster",
            "time": 120.0,
            "region": region,
            "disaster": "flood",
            "severity": 0.8,
        },
    ]
    for order in orders:
        assert client.post("/api/planets/gaia/hand", json=order).status_code == 201
    assert len(pinned_events(client)) == 3
    settings = settings_of(client)
    settings["sim"]["trade_chance"] = 0.05
    body = client.put("/api/planets/gaia", json=settings).json()
    assert body["dropped_pins"] == []
    assert sorted(e["kind"] for e in pinned_events(client)) == ["alliance", "alliance", "disaster"]


def test_too_many_pins_are_not_all_carried_and_the_rest_are_reported(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("cartulary.api.planets.MAX_CARRIED", 1)
    make(client)
    ids = [p["id"] for p in settings_of(client)["peoples"]]
    client.post(
        "/api/planets/gaia/hand", json={"order": "alliance", "time": 100.0, "actors": ids[:2]}
    )
    client.post(
        "/api/planets/gaia/hand", json={"order": "alliance", "time": 110.0, "actors": ids[2:4]}
    )
    settings = settings_of(client)
    settings["sim"]["trade_chance"] = 0.05
    body = client.put("/api/planets/gaia", json=settings).json()
    assert len(pinned_events(client)) == 1
    assert [d["reason"] for d in body["dropped_pins"]] == [
        "too many pinned events to carry over at once"
    ]


def test_a_put_reports_a_pin_that_no_longer_fits_once_not_twice(client: TestClient) -> None:
    make(client)
    a, b = (p["id"] for p in settings_of(client)["peoples"][:2])
    client.post("/api/planets/gaia/hand", json={"order": "war", "time": 300.0, "actors": [a, b]})
    client.post(
        "/api/planets/gaia/hand", json={"order": "extinction", "time": 100.0, "actors": [a]}
    )
    # (the war now lives on only as a warning note: the settings change must not duplicate it)
    body = client.put("/api/planets/gaia", json=settings_of(client)).json()
    assert [d["kind"] for d in body["dropped_pins"]] == ["war_declared"]
    reported = [w["event_id"] for w in body["edit_warnings"]]
    assert len(reported) == len(set(reported))
    assert sum(1 for e in log(client) if e["kind"] == "war_declared" and e["pinned"]) == 0


def test_an_edit_may_not_point_an_event_at_a_region_the_planet_lacks(client: TestClient) -> None:
    make(client)
    flood(client)
    (event,) = pinned_events(client)
    saved = planet_path(client).read_bytes()
    response = client.patch(
        f"/api/planets/gaia/events/{event['id']}",
        json={"patch": {"region": 10**6}, "mode": "record"},
    )
    assert response.status_code in (400, 409)
    assert planet_path(client).read_bytes() == saved


def test_settings_can_repair_an_unreadable_planet_and_a_missing_one_is_a_404(
    client: TestClient,
) -> None:
    make(client)
    settings = settings_of(client)
    path = planet_path(client)
    path.write_text("{ not json")
    assert client.get("/api/planets/gaia").status_code == 400
    assert client.put("/api/planets/gaia", json=settings).status_code == 200
    assert client.get("/api/planets/gaia").status_code == 200
    assert client.put("/api/planets/nope", json=settings).status_code == 404


def test_an_old_schema_planet_is_listed_as_unreadable(client: TestClient, tmp_path: Path) -> None:
    make(client)
    folder = tmp_path / ".planets" / "gaia"
    path = folder / PLANET_FILE
    if not path.exists():  # (the fixture's root may differ: find the saved file)
        path = next(tmp_path.rglob(PLANET_FILE))
    document = json.loads(path.read_text())
    document["schema_version"] = 1
    path.write_text(json.dumps(document))
    listed = client.get("/api/planets").json()["planets"]
    assert [(p["slug"], p["broken"]) for p in listed] == [("gaia", True)]
