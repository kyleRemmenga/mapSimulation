"""Planet variants (``/variant-state``) and comparing timelines (``/compare``)."""

from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from cartulary.api.app import create_app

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
BASE = "/api/planets/gaia"


@pytest.fixture
def client(tmp_path: Path) -> Iterator[TestClient]:
    with TestClient(create_app(tmp_path / "worlds")) as c:
        response = c.post("/api/planets", json=SMALL)
        assert response.status_code == 201, response.text
        yield c


def test_a_variant_previews_another_future_and_saves_nothing(client: TestClient) -> None:
    cut = 150.0
    events_before = client.get(f"{BASE}/events").json()
    real_end = client.get(f"{BASE}/state").json()

    def variant(n: int, time: float | None = None) -> dict[str, Any]:
        body: dict[str, Any] = {"from_time": cut, "variant": n}
        if time is not None:
            body["time"] = time
        response = client.post(f"{BASE}/variant-state", json=body)
        assert response.status_code == 200, response.text
        result: dict[str, Any] = response.json()
        return result

    early = variant(3, cut - 1)
    real_early = client.get(f"{BASE}/state", params={"time": cut - 1}).json()
    assert early["owners"] == real_early["owners"], "before the freeze it is the real history"
    assert early["variant"] == 3
    assert early["from_time"] == cut
    assert early["end_year"] == 400.0
    assert early["stats"]["events"] > 0
    assert set(early) >= set(real_early)

    finals = [variant(n)["owners"] for n in range(1, 6)]
    assert any(owners != real_end["owners"] for owners in finals)
    assert variant(2) == variant(2), "the same variant is the same future (the cache is neutral)"
    assert client.get(f"{BASE}/events").json() == events_before, "previews save nothing"
    assert client.get(f"{BASE}/state").json() == real_end

    chosen = variant(4)
    kept = client.post(f"{BASE}/reroll", json={"from_time": cut, "variant": 4})
    assert kept.status_code == 200, kept.text
    assert client.get(f"{BASE}/state").json()["owners"] == chosen["owners"], "Keep saves it"
    # the saved history changed, so an old cache entry cannot be served for the new one
    assert variant(4)["stats"]["events"] > 0


def test_variant_state_refuses_bad_input(client: TestClient) -> None:
    assert client.post(f"{BASE}/variant-state", json={"variant": 1}).status_code == 422
    too_far = {"from_time": 1e13, "variant": 1}
    assert client.post(f"{BASE}/variant-state", json=too_far).status_code == 422
    nan = client.post(
        f"{BASE}/variant-state",
        content='{"from_time": NaN, "variant": 1}',
        headers={"Content-Type": "application/json"},
    )
    assert nan.status_code == 422
    missing = client.post("/api/planets/nope/variant-state", json={"from_time": 0, "variant": 1})
    assert missing.status_code == 404
    # a time outside the span is clamped, never an error
    far = client.post(f"{BASE}/variant-state", json={"from_time": 100, "variant": 1, "time": 1e9})
    assert far.status_code == 200
    assert far.json()["time"] == 400.0


def test_compare_shows_both_timelines_and_changes_nothing(client: TestClient) -> None:
    events_before = client.get(f"{BASE}/events").json()
    response = client.post(f"{BASE}/compare", json={"variant": 5})
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["variant"] == 5
    assert body["from_time"] == 0.0
    assert (
        set(body["current"]) == set(body["alternate"]) == {"events", "counts", "alive", "peoples"}
    )
    assert body["current"]["counts"].keys() == body["alternate"]["counts"].keys()
    assert client.get(f"{BASE}/events").json() == events_before

    # keeping the other timeline is the ordinary reroll from the first year
    kept = client.post(f"{BASE}/reroll", json={"from_time": 0.0, "variant": 5})
    assert kept.status_code == 200
    assert kept.json()["event_count"] == body["alternate"]["events"]

    assert client.post(f"{BASE}/compare", json={}).status_code == 422
    assert client.post(f"{BASE}/compare", json={"variant": 10**10}).status_code == 422
    assert client.post("/api/planets/nope/compare", json={"variant": 1}).status_code == 404


def test_a_pinned_fact_is_in_both_timelines(client: TestClient) -> None:
    peoples = [p["id"] for p in client.get(BASE).json()["peoples"]]
    order = {"order": "extinction", "time": 100.0, "actors": [peoples[0]]}
    assert client.post(f"{BASE}/hand", json=order).status_code == 201
    other = client.post(f"{BASE}/variant-state", json={"from_time": 0.0, "variant": 7, "time": 400})
    assert other.status_code == 200
    assert other.json()["peoples"][peoples[0]]["alive"] is False
    comparison = client.post(f"{BASE}/compare", json={"variant": 7}).json()
    for side in ("current", "alternate"):
        row = next(p for p in comparison[side]["peoples"] if p["id"] == peoples[0])
        assert row["alive"] is False


def test_the_variant_cache_is_bounded(client: TestClient) -> None:
    for n in range(7):  # more than the cache holds: every one still answers
        response = client.post(f"{BASE}/variant-state", json={"from_time": 200, "variant": n})
        assert response.status_code == 200
