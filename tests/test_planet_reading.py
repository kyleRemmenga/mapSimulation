"""Reading a planet's history: relations, ages, colour-by and the exported chronicle."""

from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from cartulary.api.app import create_app
from cartulary.history import touches_region
from cartulary.planet.names import generate_names
from cartulary.planet.service import Planet, load_planet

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


def planet_of(client: TestClient) -> Planet:
    """The saved planet, read straight from disk (to check the API against the events itself)."""
    app: Any = client.app
    return load_planet(Path(str(app.state.store.root)) / ".planets" / "gaia")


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
    assert "Region 0" not in text  # (regions have generated names now)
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
    assert world.region_names()[0] == generate_names(planet.map, 0)[0]
    assert len(world.region_names()) == len(world.region_map().regions)


def test_a_relation_between_two_peoples_names_them_by_id_for_the_page(client: TestClient) -> None:
    body = client.get("/api/planets/gaia/relations").json()
    state = client.get("/api/planets/gaia/state").json()
    for rel in body["relations"]:
        assert rel["a"] in state["peoples"]
        assert rel["b"] in state["peoples"]
        assert rel["a"] < rel["b"]


# ---- a people's story and a region's story -----------------------------------------------------


def test_a_peoples_details_hold_their_story_at_the_year_asked(client: TestClient) -> None:
    state = client.get("/api/planets/gaia/state").json()
    pid = max(state["peoples"], key=lambda p: state["peoples"][p]["regions"])
    body = client.get(f"/api/planets/gaia/peoples/{pid}/details").json()
    assert body["people"] == pid
    assert body["time"] == 600.0
    assert {
        "key_events", "wars", "rulers", "culture", "culture_history", "epithet", "myths", "places",
        "faith", "faith_history", "relations",
    } <= set(body)  # fmt: skip
    assert body["key_events"]
    assert all("rendered" in e for e in body["key_events"])
    assert "{people:" not in " ".join(e["rendered"] for e in body["key_events"])
    assert body["rulers"]  # (a people has a line of rulers)
    assert {"held", "ruins", "founded"} <= set(body["places"])
    early = client.get(f"/api/planets/gaia/peoples/{pid}/details?time=1").json()
    assert early["time"] == 1.0
    assert len(early["key_events"]) <= len(body["key_events"])
    for rel in body["relations"]:
        assert pid in (rel["a"], rel["b"])


def test_details_for_an_unknown_people_or_planet_are_404(client: TestClient) -> None:
    assert client.get("/api/planets/gaia/peoples/nobody/details").status_code == 404
    pid = next(iter(client.get("/api/planets/gaia/state").json()["peoples"]))
    assert client.get(f"/api/planets/nope/peoples/{pid}/details").status_code == 404


def test_a_regions_story_lists_what_concerned_it_up_to_the_year(client: TestClient) -> None:
    globe = client.get("/api/planets/gaia/globe").json()
    first = globe["regions"][0]["id"]
    story = client.get(f"/api/planets/gaia/regions/{first}/story").json()
    assert story["region"] == first
    assert story["total"] == len(story["events"])
    expected = [
        e.id
        for e in planet_of(client).ordered_events()
        if e.time <= 600.0 and touches_region(e, first)
    ]
    assert [e["id"] for e in story["events"]] == expected  # (exactly what concerned the region)
    assert all(e["rendered"] for e in story["events"])
    times = [e["time"] for e in story["events"]]
    assert times == sorted(times)
    assert "{region:" not in " ".join(e["rendered"] for e in story["events"])
    mid = client.get(f"/api/planets/gaia/regions/{first}/story?time=100").json()
    assert mid["time"] == 100.0
    assert mid["total"] <= story["total"]
    assert all(e["time"] <= 100.0 for e in mid["events"])


def test_a_regions_story_keeps_the_latest_events_when_it_is_long(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("cartulary.api.planets.MAX_STORY", 3)
    regions = client.get("/api/planets/gaia/globe").json()["regions"]
    busiest = max(
        (r["id"] for r in regions),
        key=lambda r: client.get(f"/api/planets/gaia/regions/{r}/story").json()["total"],
    )
    story = client.get(f"/api/planets/gaia/regions/{busiest}/story").json()
    assert story["total"] > 3
    assert len(story["events"]) == 3
    everything = [e.id for e in planet_of(client).ordered_events() if touches_region(e, busiest)]
    assert [e["id"] for e in story["events"]] == everything[-3:]


def test_a_known_region_renders_as_its_name_in_a_story(client: TestClient) -> None:
    regions = client.get("/api/planets/gaia/globe").json()["regions"]
    for region in regions:
        story = client.get(f"/api/planets/gaia/regions/{region['id']}/story").json()
        if any(region["name"] in e["rendered"] for e in story["events"]):
            return
    pytest.fail("no story names its own region")


def test_a_regions_story_refuses_a_region_the_planet_lacks(client: TestClient) -> None:
    assert client.get("/api/planets/gaia/regions/999999/story").status_code == 404
    assert client.get("/api/planets/gaia/regions/-1/story").status_code == 422
    assert client.get("/api/planets/nope/regions/0/story").status_code == 404


def test_the_notable_view_lists_figures_and_vassal_ties_at_the_year_asked(
    client: TestClient,
) -> None:
    body = client.get("/api/planets/gaia/notable").json()
    assert body["time"] == 600.0
    assert set(body) == {"time", "figures", "vassalage"}
    assert set(body["vassalage"]) == {"ties", "spells"}
    assert all(f["gift"] for f in body["figures"])  # (only gifted rulers are notable)
    early = client.get("/api/planets/gaia/notable?time=1").json()
    assert early["time"] == 1.0
    assert len(early["vassalage"]["spells"]) <= len(body["vassalage"]["spells"])
    assert client.get("/api/planets/nope/notable").status_code == 404
