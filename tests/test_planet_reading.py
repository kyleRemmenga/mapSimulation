"""Reading a planet's history: relations, ages, colour-by and the exported chronicle."""

from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from cartulary.api.app import create_app

SETTINGS: dict[str, Any] = {
    "slug": "gaia",
    "name": "Gaia",
    "template": "continent",
    "seed": 3,
    "frequency": 12,
    "target_cells_per_region": 14,
    "peoples": 5,
    "end_year": 600.0,
}


@pytest.fixture
def client(tmp_path: Path) -> Iterator[TestClient]:
    with TestClient(create_app(tmp_path / "worlds")) as c:
        assert c.post("/api/planets", json=SETTINGS).status_code == 201
        yield c


def test_the_state_names_each_peoples_culture_and_faith(client: TestClient) -> None:
    state = client.get("/api/planets/gaia/state?time=300").json()
    for who in state["peoples"].values():
        assert {"culture", "faith"} <= set(who)
        for key in ("culture", "faith"):
            if who[key] is not None:
                assert set(who[key]) == {"id", "name"}
    assert any(p["culture"] for p in state["peoples"].values())  # (a world has cultures)


def test_relations_summarise_dealings_and_agree_with_the_world(client: TestClient) -> None:
    body = client.get("/api/planets/gaia/relations").json()
    state = client.get("/api/planets/gaia/state").json()
    assert body["time"] == 600.0
    assert body["relations"]
    wars = {frozenset((w["aggressor"], w["defender"])) for w in state["wars"]}
    assert {frozenset((r["a"], r["b"])) for r in body["relations"] if r["at_war"]} == wars
    allied = {frozenset(pair) for pair in state["alliances"]}
    assert {frozenset((r["a"], r["b"])) for r in body["relations"] if r["allied"]} == allied
    some = body["relations"][0]["a"]
    mine = client.get(f"/api/planets/gaia/relations?people={some}").json()["relations"]
    assert mine
    assert all(some in (r["a"], r["b"]) for r in mine)


def test_relations_follow_the_time_asked_and_clamp_it(client: TestClient) -> None:
    early = client.get("/api/planets/gaia/relations?time=-5000").json()
    assert early["time"] == 0.0
    assert early["relations"] == []
    late = client.get("/api/planets/gaia/relations?time=99999").json()
    assert late["time"] == 600.0
    mid = client.get("/api/planets/gaia/relations?time=200").json()
    assert mid["time"] == 200.0
    assert 0 < len(mid["relations"]) <= len(late["relations"])
    assert client.get("/api/planets/gaia/relations?time=600").json() == late
    assert client.get("/api/planets/gaia/relations?people=nobody").status_code == 404
    assert client.get("/api/planets/nope/relations").status_code == 404


def test_the_ages_of_the_world_are_named(client: TestClient) -> None:
    eras = client.get("/api/planets/gaia/eras").json()["eras"]
    for era in eras:
        assert {"name", "start", "end"} <= set(era)
        assert era["start"] <= era["end"]
    assert client.get("/api/planets/nope/eras").status_code == 404


def test_the_chronicle_is_exported_as_markdown_and_a_print_page(client: TestClient) -> None:
    export = client.get("/api/planets/gaia/export.md")
    assert export.status_code == 200
    assert export.headers["content-type"].startswith("text/markdown")
    assert export.headers["content-disposition"] == 'attachment; filename="gaia-history.md"'
    text = export.text
    assert text.startswith("# Gaia")
    assert "## Chronicle" in text
    assert "## Gazetteer" in text  # (the regions, by name, with who holds them)
    assert "Region 0" in text.split("## Gazetteer", 1)[1]
    assert "Region " in text  # (regions are called "Region N", not left as placeholders)
    assert "{region:" not in text
    assert "{people:" not in text
    page = client.get("/api/planets/gaia/print.html")
    assert page.status_code == 200
    assert page.headers["content-type"].startswith("text/html")
    assert "<h1>" in page.text
    assert client.get("/api/planets/nope/export.md").status_code == 404
    assert client.get("/api/planets/nope/print.html").status_code == 404


def test_a_planet_reads_as_a_history_world() -> None:
    """The reading helpers are typed against the protocol both worlds provide."""
    from cartulary.history import HistoryWorld
    from cartulary.planet.service import PlanetConfig, build_planet, generated_peoples

    planet = build_planet(
        PlanetConfig(
            name="P", frequency=6, target_cells_per_region=10, peoples=generated_peoples(2, 1)
        )
    )
    world: HistoryWorld = planet
    assert world.layout_status() == "ok"
    assert world.region_names()[0] == "Region 0"
    assert len(world.region_names()) == len(world.region_map().regions)


def test_a_relation_between_two_peoples_names_them_by_id_for_the_page(client: TestClient) -> None:
    body = client.get("/api/planets/gaia/relations").json()
    state = client.get("/api/planets/gaia/state").json()
    for rel in body["relations"]:
        assert rel["a"] in state["peoples"]
        assert rel["b"] in state["peoples"]
        assert rel["a"] < rel["b"]
