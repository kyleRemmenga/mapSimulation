"""Dead zones over HTTP: preview which regions a painted area covers, lay and lift a zone."""

from collections.abc import Iterator
from pathlib import Path
from typing import Any

import numpy as np
import pytest
from fastapi.testclient import TestClient

from cartulary.api.app import create_app
from cartulary.planet.service import load_planet
from test_api import make, simulated
from test_planet_api import SMALL
from test_planet_api import make as make_planet


@pytest.fixture
def client(tmp_path: Path) -> Iterator[TestClient]:
    with TestClient(create_app(tmp_path / "worlds")) as c:
        yield c


def labels_of(client: TestClient) -> tuple[np.ndarray, int, int]:
    body = client.get("/api/projects/aldoria/regions").json()
    flat = np.concatenate([np.full(n, v) for v, n in body["labels_rle"]])
    return flat.reshape(body["height"], body["width"]), body["width"], body["height"]


def cells_of(grid: np.ndarray, region: int) -> list[list[int]]:
    ys, xs = np.nonzero(grid == region)
    return [[int(x), int(y)] for x, y in zip(xs, ys, strict=True)]


def events_of(client: TestClient, slug: str = "aldoria") -> list[dict[str, Any]]:
    return client.get(f"/api/projects/{slug}/events").json()["events"]


def zone_events(client: TestClient) -> list[dict[str, Any]]:
    return [e for e in events_of(client) if e["kind"] == "zone"]


# ---- flat -----------------------------------------------------------------------------------


def test_the_preview_names_the_regions_under_the_painted_cells_and_saves_nothing(
    client: TestClient,
) -> None:
    simulated(client)
    grid, _, _ = labels_of(client)
    region = int(grid.max())
    before = client.get("/api/projects/aldoria").json()
    response = client.post(
        "/api/projects/aldoria/zone-preview", json={"cells": cells_of(grid, region)}
    )
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["regions"] == [region]
    assert len(body["names"]) == 1
    assert body["cells"] == len(cells_of(grid, region))
    assert client.get("/api/projects/aldoria").json() == before
    sparse = cells_of(grid, region)[:1]
    assert client.post("/api/projects/aldoria/zone-preview", json={"cells": sparse}).json()[
        "regions"
    ] in ([], [region])
    one = client.post(
        "/api/projects/aldoria/zone-preview", json={"cells": sparse, "min_cover": 0.0}
    ).json()
    assert one["regions"] == [region]
    assert (
        client.post("/api/projects/aldoria/zone-preview", json={"cells": []}).json()["regions"]
        == []
    )


@pytest.mark.parametrize(
    "body",
    [
        {"cells": [[10**6, 0]]},  # off the map
        {"cells": [[0, -1]]},
        {"cells": [[0, 0]], "min_cover": 2},
        {"cells": [[0, 0]], "min_cover": "all"},
        {"cells": "everything"},
        {"cells": [[0]]},
        {},
    ],
)
def test_a_bad_preview_is_refused_without_echoing_it(client: TestClient, body: Any) -> None:
    make(client)
    response = client.post("/api/projects/aldoria/zone-preview", json=body)
    assert response.status_code in (400, 422)
    assert "everything" not in response.text


def test_the_preview_of_an_unknown_project_is_a_404(client: TestClient) -> None:
    assert client.post("/api/projects/nope/zone-preview", json={"cells": []}).status_code == 404
    assert client.post("/api/projects/nope/zones", json={}).status_code in (404, 422)


def test_a_zone_is_laid_pinned_and_shown_in_the_state_and_the_region_story(
    client: TestClient,
) -> None:
    simulated(client)
    state = client.get("/api/projects/aldoria/state?time=300").json()
    held = [r for r, owner in enumerate(state["owners"]) if owner is not None][:2]
    response = client.post(
        "/api/projects/aldoria/zones",
        json={"time": 300.0, "regions": held, "strength": 0.8, "label": "Ashen Waste"},
    )
    assert response.status_code == 201, response.text
    assert "edit_warnings" in response.json()
    (event,) = zone_events(client)
    assert event["pinned"]
    assert event["source"] == "dm"
    assert event["payload"]["regions"] == sorted(held)
    assert "Ashen Waste" in event["text"]
    assert "dead zone" in event["rendered"]
    assert "{region" not in event["rendered"]
    after = client.get("/api/projects/aldoria/state?time=400").json()
    assert after["scars"][str(held[0])]["kind"] == "dead"
    assert after["scars"][str(held[0])]["strength"] == 0.8
    early = client.get("/api/projects/aldoria/state?time=299").json()
    assert str(held[0]) not in early["scars"]
    story = client.get(f"/api/projects/aldoria/events?region={held[1]}").json()
    assert any("dead zone" in e["rendered"] for e in story["events"])
    touched = client.get("/api/projects/aldoria/events?touched=true").json()
    assert str(held[1]) in {str(k) for k in touched["touched"]}


def test_a_zone_can_be_lifted_and_deleted_through_the_ordinary_routes(client: TestClient) -> None:
    simulated(client)
    state = client.get("/api/projects/aldoria/state?time=300").json()
    held = [r for r, owner in enumerate(state["owners"]) if owner is not None][:1]
    assert (
        client.post(
            "/api/projects/aldoria/zones", json={"time": 300.0, "regions": held}
        ).status_code
        == 201
    )
    lifted = client.post(
        "/api/projects/aldoria/zones", json={"action": "clear", "time": 450.0, "regions": held}
    )
    assert lifted.status_code == 201, lifted.text
    assert str(held[0]) in client.get("/api/projects/aldoria/state?time=449").json()["scars"]
    assert str(held[0]) not in client.get("/api/projects/aldoria/state?time=450").json()["scars"]
    paint = next(e for e in zone_events(client) if e["payload"]["action"] == "paint")
    gone = client.delete(f"/api/projects/aldoria/events/{paint['id']}")
    assert gone.status_code in (200, 409)  # (the clear no longer has a zone to lift)
    if gone.status_code == 200:
        assert [e["payload"]["action"] for e in zone_events(client)] in (["clear"], [])


@pytest.mark.parametrize(
    "body",
    [
        {"time": 300.0, "regions": []},
        {"time": 300.0, "regions": [10**6]},
        {"time": 300.0, "regions": [0], "strength": 0},
        {"time": 300.0, "regions": [0], "strength": 3},
        {"time": 300.0, "regions": [0], "until": 100.0},  # ends before it starts
        {"time": 300.0, "regions": [0], "action": "raze"},
        {"time": 300.0, "regions": [0], "action": "clear"},  # nothing stands
        {"time": 1e13, "regions": [0]},
        {"time": 99999.0, "regions": [0]},  # outside the simulated period
        {"regions": [0]},
        {"time": "now", "regions": [0]},
        {"time": 300.0, "regions": list(range(6000))},
    ],
)
def test_a_bad_zone_is_refused_and_nothing_changes(client: TestClient, body: Any) -> None:
    simulated(client)
    before = client.get("/api/projects/aldoria").json()["event_count"]
    response = client.post("/api/projects/aldoria/zones", json=body)
    assert response.status_code in (400, 409, 422), response.text
    assert "raze" not in response.text
    assert "now" not in response.text.replace("nothing", "")
    assert client.get("/api/projects/aldoria").json()["event_count"] == before


def test_zones_need_a_project_that_exists(client: TestClient) -> None:
    response = client.post("/api/projects/nope/zones", json={"time": 1.0, "regions": [0]})
    assert response.status_code == 404


# ---- planets --------------------------------------------------------------------------------


def planet_regions(client: TestClient) -> list[dict[str, Any]]:
    body: list[dict[str, Any]] = client.get("/api/planets/gaia/globe").json()["regions"]
    return body


def test_a_planet_preview_takes_cells_or_regions(client: TestClient, tmp_path: Path) -> None:
    make_planet(client)
    planet = load_planet(tmp_path / "worlds" / ".planets" / "gaia")
    labels = np.asarray(planet.map.labels)
    region = int(labels.max())
    cells = [int(c) for c in np.flatnonzero(labels == region)]
    by_cells = client.post("/api/planets/gaia/zone-preview", json={"cells": cells})
    assert by_cells.status_code == 200, by_cells.text
    assert by_cells.json()["regions"] == [region]
    assert len(by_cells.json()["names"]) == 1
    by_region = client.post("/api/planets/gaia/zone-preview", json={"regions": [region, 0]})
    assert by_region.json()["regions"] == [0, region]
    both = client.post(
        "/api/planets/gaia/zone-preview", json={"cells": cells, "regions": [0], "min_cover": 1.0}
    )
    assert both.json()["regions"] == [0, region]
    assert client.post("/api/planets/gaia/zone-preview", json={}).json()["regions"] == []


@pytest.mark.parametrize(
    "body",
    [
        {"cells": [10**8]},
        {"regions": [10**6]},
        {"cells": [-1]},
        {"cells": ["x"]},
        {"min_cover": -1},
    ],
)
def test_a_bad_planet_preview_is_refused(client: TestClient, body: Any) -> None:
    make_planet(client)
    assert client.post("/api/planets/gaia/zone-preview", json=body).status_code in (400, 422)
    assert client.post("/api/planets/nope/zone-preview", json={}).status_code == 404


def test_a_planet_zone_is_pinned_drawn_and_survives_new_settings(client: TestClient) -> None:
    make_planet(client)
    held = [
        r
        for r, owner in enumerate(client.get("/api/planets/gaia/state?time=150").json()["owners"])
        if owner is not None
    ][:2]
    response = client.post(
        "/api/planets/gaia/zones", json={"time": 150.0, "regions": held, "strength": 1.0}
    )
    assert response.status_code == 201, response.text
    assert response.json()["edit_warnings"] == []
    state = client.get("/api/planets/gaia/state?time=300").json()
    assert state["scars"][str(held[0])]["kind"] == "dead"
    assert str(held[0]) not in client.get("/api/planets/gaia/state?time=100").json()["scars"]
    events = client.get("/api/planets/gaia/events").json()["events"]
    (zone,) = [e for e in events if e["kind"] == "zone"]
    assert zone["pinned"]
    assert zone["region"] == min(held)
    settings = client.get("/api/planets/gaia").json()["config"]
    again = client.put("/api/planets/gaia", json={**settings, "slug": "gaia"})
    assert again.status_code == 200, again.text
    assert again.json()["dropped_pins"] == []
    events = client.get("/api/planets/gaia/events").json()["events"]
    assert [e["kind"] for e in events].count("zone") == 1
    lifted = client.post(
        "/api/planets/gaia/zones", json={"action": "clear", "time": 350.0, "regions": held}
    )
    assert lifted.status_code == 201, lifted.text
    assert str(held[0]) not in client.get("/api/planets/gaia/state?time=360").json()["scars"]


def test_bad_planet_zones_are_refused(client: TestClient) -> None:
    make_planet(client)
    assert SMALL["slug"] == "gaia"
    bad: list[dict[str, Any]] = [
        {"time": 150.0, "regions": []},
        {"time": 150.0, "regions": [10**6]},
        {"time": 150.0, "regions": [0], "strength": 7},
        {"time": 150.0, "regions": [0], "action": "clear"},
    ]
    for body in bad:
        assert client.post("/api/planets/gaia/zones", json=body).status_code in (400, 409, 422)
    assert (
        client.post("/api/planets/nope/zones", json={"time": 1, "regions": [0]}).status_code == 404
    )
