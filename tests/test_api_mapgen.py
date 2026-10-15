"""Map templates and terrain stamps over the HTTP API."""

from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from mapsimulation.api.app import create_app
from mapsimulation.mapgen import MAX_DIMENSION, Template
from test_sim_setup_run import map_png


@pytest.fixture
def client(tmp_path: Path) -> Iterator[TestClient]:
    with TestClient(create_app(tmp_path / "worlds")) as c:
        yield c


def from_template(client: TestClient, slug: str = "gen", **fields: Any) -> Any:
    data = {"slug": slug, "name": "Gen", "template": "continent", "width": "64", "height": "48"}
    return client.post("/api/projects", data={**data, **fields})


@pytest.mark.parametrize("template", [t.value for t in Template])
def test_create_from_each_template(client: TestClient, template: str) -> None:
    response = from_template(client, template=template, seed="3")
    assert response.status_code == 201, response.text
    body = response.json()
    assert (body["width"], body["height"]) == (64, 48)
    assert body["region_count"] >= 1
    terrain = client.get("/api/projects/gen/terrain").json()
    assert len(terrain["rows"]) == 48
    assert client.get("/api/projects/gen/map").headers["content-type"] == "image/png"


def test_template_creation_is_deterministic_and_map_seed_overrides_seed(client: TestClient) -> None:
    from_template(client, "a", seed="4")
    from_template(client, "b", seed="4")
    from_template(client, "c", seed="9", map_seed="4")
    rows = {s: client.get(f"/api/projects/{s}/terrain").json()["rows"] for s in "abc"}
    assert rows["a"] == rows["b"] == rows["c"]


def test_large_generated_maps_are_not_downscaled(client: TestClient) -> None:
    response = from_template(client, width="400", height="300")
    assert response.status_code == 201, response.text
    assert (response.json()["width"], response.json()["height"]) == (400, 300)


def test_exactly_one_source_is_required(client: TestClient) -> None:
    both = client.post(
        "/api/projects",
        data={"slug": "x", "name": "X", "template": "continent"},
        files={"map": ("m.png", map_png(), "image/png")},
    )
    neither = client.post("/api/projects", data={"slug": "x", "name": "X"})
    assert both.status_code == 400
    assert neither.status_code == 400
    assert client.get("/api/projects").json() == []


@pytest.mark.parametrize(
    "fields",
    [
        {"template": "lava"},
        {"width": "4"},
        {"height": str(MAX_DIMENSION + 1)},
        {"map_seed": "-1"},
        {"seed": "-1"},
    ],
)
def test_bad_template_fields_are_refused(client: TestClient, fields: dict[str, str]) -> None:
    response = from_template(client, **fields)
    assert response.status_code == 422
    assert "lava" not in response.text
    assert client.get("/api/projects").json() == []


def test_preview_matches_what_creation_makes(client: TestClient) -> None:
    body = {"template": "islands", "width": 64, "height": 48, "seed": 6}
    preview = client.post("/api/map-templates/preview", json=body)
    assert preview.status_code == 200
    from_template(client, template="islands", seed="6")
    assert preview.json()["rows"] == client.get("/api/projects/gen/terrain").json()["rows"]
    assert set(preview.json()["legend"]) == set("~.f^:*")


@pytest.mark.parametrize(
    "body",
    [
        {"template": "continent", "width": 3},
        {"template": "continent", "height": MAX_DIMENSION + 1},
        {"template": "nope"},
        {"template": "continent", "seed": -5},
    ],
)
def test_preview_validates(client: TestClient, body: dict[str, Any]) -> None:
    assert client.post("/api/map-templates/preview", json=body).status_code == 422


def test_stamp_preview_is_read_only_and_applies_through_corrections(client: TestClient) -> None:
    from_template(client)
    before = client.get("/api/projects/gen/terrain").json()["rows"]
    stamp = {"kind": "lake", "points": [[32, 24]], "size": 6, "seed": 1}
    response = client.post("/api/projects/gen/terrain-stamp", json=stamp)
    assert response.status_code == 200, response.text
    cells = response.json()["cells"]
    assert client.get("/api/projects/gen/terrain").json()["rows"] == before  # nothing saved
    assert client.post("/api/projects/gen/terrain-stamp", json=stamp).json()["cells"] == cells
    mountains = client.post(
        "/api/projects/gen/terrain-stamp",
        json={"kind": "mountains", "points": [[10, 24], [50, 24]], "size": 5, "seed": 2},
    ).json()["cells"]
    assert all(c["terrain"] in {"mountain", "snow"} for c in mountains)
    assert mountains
    applied = client.put("/api/projects/gen/terrain-corrections", json={"corrections": mountains})
    assert applied.status_code == 200, applied.text
    after = client.get("/api/projects/gen/terrain").json()["rows"]
    assert after != before


def test_stamp_requests_are_validated(client: TestClient) -> None:
    from_template(client)
    url = "/api/projects/gen/terrain-stamp"
    ok = {"kind": "lake", "points": [[5, 5]], "size": 3}
    assert client.post(url, json=ok).status_code == 200
    bad_bodies = [
        {**ok, "kind": "volcano"},
        {**ok, "points": []},
        {**ok, "points": [[5, 5]] * 500},
        {**ok, "size": 0},
        {**ok, "size": 500},
        {**ok, "points": [[999, 5]]},  # outside the map
    ]
    for body in bad_bodies:
        response = client.post(url, json=body)
        assert response.status_code == (400 if body["points"] == [[999, 5]] else 422), body
        assert "volcano" not in response.text
    assert client.post("/api/projects/missing/terrain-stamp", json=ok).status_code == 404
