"""The HTTP API: the whole DM workflow, errors, and the security properties."""

import threading
from collections.abc import Iterator
from itertools import pairwise
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from cartulary.api import app as app_module
from cartulary.api.app import create_app
from cartulary.storage import load_project
from test_sim_setup_run import map_png


@pytest.fixture
def client(tmp_path: Path) -> Iterator[TestClient]:
    with TestClient(create_app(tmp_path / "worlds")) as c:
        yield c


def make(client: TestClient, slug: str = "aldoria", **fields: Any) -> dict[str, Any]:
    data = {"slug": slug, "name": "Aldoria", "seed": "5", "target_cells_per_region": "60", **fields}
    response = client.post(
        "/api/projects", data=data, files={"map": ("m.png", map_png(), "image/png")}
    )
    assert response.status_code == 201, response.text
    body: dict[str, Any] = response.json()
    return body


def simulated(client: TestClient, slug: str = "aldoria", peoples: int = 8) -> dict[str, Any]:
    make(client, slug)
    assert (
        client.post(f"/api/projects/{slug}/peoples/fill", json={"count": peoples}).status_code
        == 200
    )
    response = client.post(f"/api/projects/{slug}/simulate")
    assert response.status_code == 200, response.text
    body: dict[str, Any] = response.json()
    return body


# ---- projects --------------------


def test_health_and_empty_list(client: TestClient) -> None:
    assert client.get("/api/health").json() == {"status": "ok"}
    assert client.get("/api/projects").json() == []


def test_create_list_get_and_the_map_round_trip(client: TestClient) -> None:
    body = make(client)
    assert body["slug"] == "aldoria"
    assert body["name"] == "Aldoria"
    assert body["event_count"] == 0
    assert body["layout_status"] == "not-applicable"
    assert body["width"] > 0
    assert body["region_count"] > 3
    assert client.get("/api/projects").json() == [{"slug": "aldoria", "name": "Aldoria"}]
    assert client.get("/api/projects/aldoria").json() == body
    image = client.get("/api/projects/aldoria/map")
    assert image.status_code == 200
    assert image.headers["content-type"] == "image/png"
    assert image.content == map_png()
    assert image.headers["x-content-type-options"] == "nosniff"


def test_projects_survive_a_server_restart(tmp_path: Path) -> None:
    root = tmp_path / "worlds"
    with TestClient(create_app(root)) as first:
        simulated(first)
    with TestClient(create_app(root)) as second:
        assert second.get("/api/projects/aldoria").json()["event_count"] > 50
    assert load_project(root / "aldoria").config.name == "Aldoria"


def test_creating_the_same_project_twice_is_a_conflict(client: TestClient) -> None:
    make(client)
    response = client.post(
        "/api/projects",
        data={"slug": "aldoria", "name": "Again"},
        files={"map": ("m.png", map_png(), "image/png")},
    )
    assert response.status_code == 409
    assert client.get("/api/projects/aldoria").json()["name"] == "Aldoria"


def test_bad_uploads_are_rejected(client: TestClient) -> None:
    files = {"map": ("m.png", b"not an image", "image/png")}
    assert (
        client.post("/api/projects", data={"slug": "x", "name": "X"}, files=files).status_code
        == 400
    )
    assert client.get("/api/projects").json() == []  # nothing half-created
    empty_name = client.post(
        "/api/projects",
        data={"slug": "x", "name": " "},
        files={"map": ("m.png", map_png(), "image/png")},
    )
    assert empty_name.status_code == 400
    missing = client.post("/api/projects", data={"slug": "x", "name": "X"})
    assert missing.status_code == 400  # neither a map nor a template


@pytest.mark.parametrize(
    "slug", ["../evil", "A", "has space", "a/b", "-x", "x" * 65, "..", ".hidden", ""]
)
def test_only_valid_slugs_are_accepted(client: TestClient, slug: str, tmp_path: Path) -> None:
    response = client.post(
        "/api/projects",
        data={"slug": slug, "name": "X"},
        files={"map": ("m.png", map_png(), "image/png")},
    )
    assert response.status_code == 422
    assert list((tmp_path / "worlds").iterdir()) == []
    assert not (tmp_path / "evil").exists()


@pytest.mark.parametrize(
    "path",
    ["/api/projects/..%2Fetc", "/api/projects/%2e%2e", "/api/projects/a%2Fb", "/api/projects/A"],
)
def test_path_traversal_attempts_never_reach_the_filesystem(client: TestClient, path: str) -> None:
    make(client)
    assert client.get(path).status_code in {404, 422}
    assert client.delete(path + "?confirm=x").status_code in {404, 405, 422}


def test_unknown_projects_are_404(client: TestClient) -> None:
    for path in ("", "/map", "/terrain", "/regions", "/events"):
        assert client.get(f"/api/projects/nope{path}").status_code == 404


def test_oversized_requests_are_refused(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(app_module, "MAX_JSON_BODY", 50)
    make(client)
    big = client.post("/api/projects/aldoria/peoples/fill", json={"count": 1, "padding": "x" * 500})
    assert big.status_code == 413
    monkeypatch.setattr(app_module, "MAX_MAP_BYTES", 100)
    monkeypatch.setattr(app_module, "MAX_UPLOAD_BODY", 2000)
    huge = client.post(
        "/api/projects",
        data={"slug": "other", "name": "O"},
        files={"map": ("m.png", map_png(), "image/png")},
    )
    assert huge.status_code == 413
    assert client.get("/api/projects/other").status_code == 404


def test_concurrent_creation_of_one_name_has_exactly_one_winner(tmp_path: Path) -> None:
    app = create_app(tmp_path / "worlds")
    statuses: list[int] = []

    def attempt() -> None:
        with TestClient(app) as c:
            r = c.post(
                "/api/projects",
                data={"slug": "race", "name": "R"},
                files={"map": ("m.png", map_png(), "image/png")},
            )
            statuses.append(r.status_code)

    threads = [threading.Thread(target=attempt) for _ in range(4)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert sorted(statuses) == [201, 409, 409, 409]
    load_project(tmp_path / "worlds" / "race")  # and the stored project is intact


def test_deleting_a_project_needs_confirmation_and_cleans_up(
    client: TestClient, tmp_path: Path
) -> None:
    make(client)
    assert client.delete("/api/projects/aldoria").status_code == 400
    assert client.delete("/api/projects/aldoria?confirm=wrong").status_code == 400
    assert client.get("/api/projects/aldoria").status_code == 200
    assert client.delete("/api/projects/aldoria?confirm=aldoria").status_code == 204
    assert client.get("/api/projects/aldoria").status_code == 404
    assert not (tmp_path / "worlds" / "aldoria").exists()
    assert client.delete("/api/projects/aldoria?confirm=aldoria").status_code == 404


def test_deleting_refuses_to_remove_files_it_did_not_create(
    client: TestClient, tmp_path: Path
) -> None:
    make(client)
    stray = tmp_path / "worlds" / "aldoria" / "notes.txt"
    stray.write_text("mine")
    assert client.delete("/api/projects/aldoria?confirm=aldoria").status_code == 400
    assert stray.read_text() == "mine"  # user data is never deleted


# ---- terrain, regions, names --------------------


def test_terrain_and_region_views(client: TestClient) -> None:
    make(client)
    terrain = client.get("/api/projects/aldoria/terrain").json()
    assert len(terrain["rows"]) == terrain["height"]
    assert all(len(r) == terrain["width"] for r in terrain["rows"])
    assert set("".join(terrain["rows"])) <= set(terrain["legend"])
    assert terrain["rows"][0][0] == "~"  # the test map has a water border

    regions = client.get("/api/projects/aldoria/regions").json()
    assert sum(count for _, count in regions["labels_rle"]) == regions["width"] * regions["height"]
    ids = [r["id"] for r in regions["regions"]]
    assert ids == list(range(len(ids)))
    assert len({r["name"] for r in regions["regions"]}) == len(ids)
    first = regions["regions"][0]
    assert set(first) >= {
        "name",
        "landmass",
        "cells",
        "centroid",
        "dominant_terrain",
        "coastal",
        "neighbors",
    }


def test_terrain_corrections_and_the_layout_guard(client: TestClient) -> None:
    simulated(client)
    terrain = client.get("/api/projects/aldoria/terrain").json()
    land = next(
        (x, y) for y, row in enumerate(terrain["rows"]) for x, c in enumerate(row) if c != "~"
    )
    fix = {"corrections": [{"x": land[0], "y": land[1], "terrain": "water"}]}
    refused = client.put("/api/projects/aldoria/terrain-corrections", json=fix)
    assert refused.status_code == 400  # it would change the layout the history refers to
    assert "discard_history" in refused.json()["detail"]
    assert client.get("/api/projects/aldoria").json()["event_count"] > 0  # nothing was lost
    allowed = client.put(
        "/api/projects/aldoria/terrain-corrections", json={**fix, "discard_history": True}
    )
    assert allowed.status_code == 200
    assert allowed.json()["event_count"] == 0
    assert client.get("/api/projects/aldoria/terrain").json()["rows"][land[1]][land[0]] == "~"
    bad = client.put(
        "/api/projects/aldoria/terrain-corrections",
        json={"corrections": [{"x": 0, "y": 0, "terrain": "lava"}]},
    )
    assert bad.status_code == 400


def test_naming_regions_by_cell_and_resetting(client: TestClient) -> None:
    make(client)
    regions = client.get("/api/projects/aldoria/regions").json()
    target = regions["regions"][2]
    cx, cy = (round(v) for v in target["centroid"])
    cell = {"x": cx, "y": cy}
    owner = next(r for r in regions["regions"] if r["id"] == _region_at(client, cx, cy))
    renamed = client.put("/api/projects/aldoria/region-names", json={**cell, "name": "Duskmarch"})
    assert renamed.status_code == 200
    after = client.get("/api/projects/aldoria/regions").json()
    assert next(r for r in after["regions"] if r["id"] == owner["id"])["name"] == "Duskmarch"
    reset = client.delete(f"/api/projects/aldoria/region-names?x={cx}&y={cy}")
    assert reset.status_code == 200
    back = client.get("/api/projects/aldoria/regions").json()
    assert next(r for r in back["regions"] if r["id"] == owner["id"])["name"] == owner["name"]
    assert (
        client.put(
            "/api/projects/aldoria/region-names", json={"x": 0, "y": 0, "name": "Sea"}
        ).status_code
        == 400
    )
    assert (
        client.put("/api/projects/aldoria/region-names", json={**cell, "name": ""}).status_code
        == 400
    )


def _region_at(client: TestClient, x: int, y: int) -> int:
    regions = client.get("/api/projects/aldoria/regions").json()
    index = y * regions["width"] + x
    seen = 0
    for value, count in regions["labels_rle"]:
        seen += count
        if index < seen:
            return int(value)
    raise AssertionError("cell outside the map")


# ---- peoples --------------------


def test_peoples_lifecycle(client: TestClient) -> None:
    make(client)
    added = client.post(
        "/api/projects/aldoria/peoples",
        json={"id": "ash", "name": "Ash Clans", "belligerence": 0.9, "color": "#aa3322"},
    )
    assert added.status_code == 201
    assert [p["id"] for p in added.json()["peoples"]] == ["ash"]
    assert (
        client.post("/api/projects/aldoria/peoples", json={"id": "ash", "name": "Dup"}).status_code
        == 400
    )
    assert (
        client.post(
            "/api/projects/aldoria/peoples", json={"id": "x", "name": "X", "belligerence": 3}
        ).status_code
        == 400
    )
    assert (
        client.post("/api/projects/aldoria/peoples", json={"id": "Bad Id", "name": "X"}).status_code
        == 400
    )

    patched = client.patch(
        "/api/projects/aldoria/peoples/ash", json={"honor": 0.2, "name": "Ash Folk"}
    )
    assert patched.status_code == 200
    ash = patched.json()["peoples"][0]
    assert (ash["honor"], ash["name"], ash["belligerence"]) == (0.2, "Ash Folk", 0.9)
    assert ash["temperament"]  # derived label, never stored
    assert ash["favor"] == 0.0  # (plot armor starts off)
    favoured = client.patch("/api/projects/aldoria/peoples/ash", json={"favor": 0.8})
    assert favoured.status_code == 200
    assert favoured.json()["peoples"][0]["favor"] == 0.8
    assert client.patch("/api/projects/aldoria/peoples/ash", json={"favor": 2}).status_code == 400
    assert (
        client.patch("/api/projects/aldoria/peoples/ash", json={"id": "other"}).status_code == 400
    )
    assert client.patch("/api/projects/aldoria/peoples/ash", json={"honor": 7}).status_code == 400
    assert (
        client.patch("/api/projects/aldoria/peoples/ghost", json={"name": "G"}).status_code == 400
    )

    filled = client.post("/api/projects/aldoria/peoples/fill", json={"count": 3})
    assert len(filled.json()["peoples"]) == 4
    assert client.post("/api/projects/aldoria/peoples/fill", json={"count": -1}).status_code == 422

    removed = client.delete("/api/projects/aldoria/peoples/ash")
    assert [p["id"] for p in removed.json()["peoples"]] == [
        p["id"] for p in filled.json()["peoples"][1:]
    ]


def test_choosing_a_homeland_records_the_layout_and_is_used(client: TestClient) -> None:
    make(client)
    client.post("/api/projects/aldoria/peoples", json={"id": "ash", "name": "Ash"})
    client.post("/api/projects/aldoria/peoples/fill", json={"count": 2})
    home = client.put("/api/projects/aldoria/peoples/ash/homeland", json={"region": 4})
    assert home.status_code == 200
    assert home.json()["layout_status"] == "ok"
    assert next(p for p in home.json()["peoples"] if p["id"] == "ash")["home_region"] == 4
    ran = client.post("/api/projects/aldoria/simulate")
    founding = client.get("/api/projects/aldoria/peoples/ash/log").json()["events"][0]
    assert ran.status_code == 200
    assert founding["kind"] == "founding"
    assert founding["region"] == 4
    assert (
        client.put("/api/projects/aldoria/peoples/ash/homeland", json={"region": 99999}).status_code
        == 400
    )
    assert (
        client.put("/api/projects/aldoria/peoples/ghost/homeland", json={"region": 1}).status_code
        == 400
    )


def test_a_people_with_history_cannot_be_deleted(client: TestClient) -> None:
    body = simulated(client)
    victim = body["peoples"][0]["id"]
    assert client.delete(f"/api/projects/aldoria/peoples/{victim}").status_code == 400
    assert len(client.get("/api/projects/aldoria").json()["peoples"]) == 8


# ---- simulating and reading history --------------------


def test_simulation_rules(client: TestClient) -> None:
    make(client)
    assert client.post("/api/projects/aldoria/simulate").status_code == 400  # no peoples yet
    client.post("/api/projects/aldoria/peoples/fill", json={"count": 6})
    body = client.post("/api/projects/aldoria/simulate").json()
    assert body["event_count"] > 30
    assert body["layout_status"] == "ok"
    assert client.post("/api/projects/aldoria/simulate").status_code == 400  # already has history
    cleared = client.delete("/api/projects/aldoria/history")
    assert cleared.json()["event_count"] == 0
    assert client.post("/api/projects/aldoria/simulate").status_code == 200  # and can run again


def test_reading_events_with_filters_pages_and_rendered_names(client: TestClient) -> None:
    body = simulated(client)
    page = client.get("/api/projects/aldoria/events?limit=50").json()
    assert page["total"] == body["event_count"]
    assert len(page["events"]) == 50
    assert all("{" not in e["rendered"] for e in page["events"])
    assert [e["time"] for e in page["events"]] == sorted(e["time"] for e in page["events"])
    second = client.get("/api/projects/aldoria/events?limit=50&offset=50").json()
    assert second["events"][0]["id"] != page["events"][0]["id"]

    wars = client.get("/api/projects/aldoria/events?kind=war_declared").json()
    assert wars["total"] > 0
    assert {e["kind"] for e in wars["events"]} == {"war_declared"}
    pid = body["peoples"][0]["id"]
    mine = client.get(f"/api/projects/aldoria/events?people={pid}&limit=1000").json()
    assert all(pid in e["actors"] for e in mine["events"])
    window = client.get("/api/projects/aldoria/events?start=100&end=200&limit=1000").json()
    assert all(100 <= e["time"] <= 200 for e in window["events"])
    assert client.get("/api/projects/aldoria/events?kind=bogus").status_code == 422
    assert client.get("/api/projects/aldoria/events?limit=0").status_code == 422

    log = client.get(f"/api/projects/aldoria/peoples/{pid}/log").json()
    assert log["events"][0]["kind"] == "founding"
    assert pid in log["events"][0]["actors"]
    assert client.get("/api/projects/aldoria/peoples/ghost/log").status_code == 404


def test_renaming_a_people_changes_every_rendered_line(client: TestClient) -> None:
    body = simulated(client)
    pid = body["peoples"][0]["id"]
    before = client.get(f"/api/projects/aldoria/peoples/{pid}/log").json()["events"][0]["rendered"]
    client.patch(f"/api/projects/aldoria/peoples/{pid}", json={"name": "The Unbowed"})
    after = client.get(f"/api/projects/aldoria/peoples/{pid}/log").json()["events"][0]["rendered"]
    assert "The Unbowed" in after
    assert "The Unbowed" not in before


# ---- editing history --------------------


def test_editing_events_through_the_api(client: TestClient) -> None:
    simulated(client)
    events = client.get("/api/projects/aldoria/events?limit=1000").json()["events"]
    target = events[6]
    text = client.patch(
        f"/api/projects/aldoria/events/{target['id']}",
        json={"patch": {"text": "Remembered otherwise."}},
    )
    assert text.status_code == 200
    assert text.json()["edit_warnings"] == []
    after = client.get("/api/projects/aldoria/events?limit=1000").json()["events"]
    edited = next(e for e in after if e["id"] == target["id"])
    assert (edited["text"], edited["pinned"], edited["source"]) == (
        "Remembered otherwise.",
        True,
        "dm",
    )
    assert [e["id"] for e in after] == [e["id"] for e in events]  # a text edit regenerates nothing

    war = next(
        e for e in after if e["kind"] == "war_declared" and not e["payload"].get("intervention")
    )
    gone = client.delete(f"/api/projects/aldoria/events/{war['id']}")
    assert gone.status_code == 200
    ids = [e["id"] for e in client.get("/api/projects/aldoria/events?limit=1000").json()["events"]]
    assert war["id"] not in ids

    assert (
        client.patch("/api/projects/aldoria/events/nope", json={"patch": {"text": "x"}}).status_code
        == 404
    )
    assert (
        client.patch(
            f"/api/projects/aldoria/events/{target['id']}", json={"patch": {"id": "z"}}
        ).status_code
        == 400
    )
    assert (
        client.patch(
            f"/api/projects/aldoria/events/{target['id']}", json={"patch": {}, "mode": "bogus"}
        ).status_code
        == 422
    )


def test_record_mode_conflicts_are_409(client: TestClient) -> None:
    simulated(client)
    events = client.get("/api/projects/aldoria/events?limit=1000").json()["events"]
    war = next(e for e in events if e["kind"] == "war_declared")
    response = client.delete(f"/api/projects/aldoria/events/{war['id']}?mode=record")
    assert response.status_code == 409
    assert "resimulate" in response.json()["detail"]
    assert any(
        e["id"] == war["id"]
        for e in client.get("/api/projects/aldoria/events?limit=1000").json()["events"]
    )


def test_adding_a_note_and_rerolling_the_future_with_warnings(client: TestClient) -> None:
    simulated(client)
    added = client.post(
        "/api/projects/aldoria/events",
        json={"time": 300.5, "kind": "note", "text": "A comet was seen."},
    )
    assert added.status_code == 201
    notes = client.get("/api/projects/aldoria/events?kind=note&limit=1000").json()["events"]
    comet = next(e for e in notes if e["text"] == "A comet was seen.")
    assert comet["pinned"]
    assert comet["source"] == "dm"
    assert comet["id"].startswith("dm")

    rolled = client.post("/api/projects/aldoria/reroll", json={"from_time": 200.0, "variant": 1})
    assert rolled.status_code == 200
    assert "edit_warnings" in rolled.json()
    still = client.get("/api/projects/aldoria/events?kind=note&limit=1000").json()["events"]
    assert any(e["id"] == comet["id"] for e in still)  # pinned notes survive a re-roll
    assert (
        client.post("/api/projects/aldoria/events", json={"time": 1, "kind": "nope"}).status_code
        == 400
    )
    infinite = client.post(
        "/api/projects/aldoria/reroll",
        content='{"from_time": Infinity}',
        headers={"content-type": "application/json"},
    )
    assert infinite.status_code in {400, 422}


def test_the_dms_hand_binds_and_frees_a_vassal(client: TestClient) -> None:
    simulated(client)
    state = client.get("/api/projects/aldoria/state?time=100").json()
    alive = [pid for pid, p in state["peoples"].items() if p["alive"]]
    url = "/api/projects/aldoria/hand"
    # (the history may already tie some pair: take the first pair the world at that year allows)
    bound: tuple[str, str] | None = None
    for suzerain in alive:
        for vassal in alive:
            if suzerain == vassal:
                continue
            order = {"order": "vassalize", "time": 100.0, "actors": [suzerain, vassal]}
            if client.post(url, json=order).status_code == 201:
                bound = (suzerain, vassal)
                break
        if bound:
            break
    assert bound is not None
    events = client.get("/api/projects/aldoria/events?limit=1000").json()["events"]
    ordered = [e for e in events if e["source"] == "dm"]
    assert [(e["kind"], e["actors"]) for e in ordered] == [("vassal", list(bound))]
    assert ordered[0]["pinned"]
    just_after = client.get(f"/api/projects/aldoria/state?time={ordered[0]['time']}").json()
    assert {"vassal": bound[1], "suzerain": bound[0]}.items() <= just_after["vassals"][0].items()
    nonsense = {"order": "release_vassal", "time": 100.0, "actors": [bound[1], bound[0]]}
    assert client.post(url, json=nonsense).status_code == 400  # (the wrong way round)


def test_the_dms_hand_crowns_a_key_figure(client: TestClient) -> None:
    simulated(client)
    state = client.get("/api/projects/aldoria/state?time=100").json()
    pid = next(pid for pid, p in state["peoples"].items() if p["alive"])
    url = "/api/projects/aldoria/hand"
    missing = {"order": "crown_figure", "time": 100.0, "actors": [pid]}
    assert client.post(url, json=missing).status_code == 400  # (a figure needs its gift)
    order = {**missing, "gift": "reformer", "name": "Vessa"}
    assert client.post(url, json=order).status_code == 201
    details = client.get(f"/api/projects/aldoria/peoples/{pid}/details").json()
    mine = next(r for r in details["rulers"] if r["gift"] == "reformer")
    assert mine["name"] == "Vessa"
    assert mine["start"] == 100.0


def test_the_notable_view_lists_a_crowned_figure_at_the_year_asked(client: TestClient) -> None:
    simulated(client)
    state = client.get("/api/projects/aldoria/state?time=100").json()
    pid = next(pid for pid, p in state["peoples"].items() if p["alive"])
    order = {
        "order": "crown_figure",
        "time": 100.0,
        "actors": [pid],
        "gift": "reformer",
        "name": "Vessa",
    }
    assert client.post("/api/projects/aldoria/hand", json=order).status_code == 201
    body = client.get("/api/projects/aldoria/notable").json()
    mine = next(f for f in body["figures"] if f["name"] == "Vessa")
    assert (mine["people"], mine["gift"], mine["start"]) == (pid, "reformer", 100.0)
    assert set(body["vassalage"]) == {"ties", "spells"}
    before = client.get("/api/projects/aldoria/notable?time=50").json()
    assert all(f["name"] != "Vessa" for f in before["figures"])  # (not crowned yet)
    assert client.get("/api/projects/nope/notable").status_code == 404


def test_the_dms_hand_orders_a_disaster_and_a_war(client: TestClient) -> None:
    body = simulated(client)
    alive = [
        pid
        for pid, p in client.get("/api/projects/aldoria/state?time=100").json()["peoples"].items()
        if p["alive"]
    ]
    assert body["peoples"]
    assert len(alive) >= 2
    a, b = alive[:2]
    war = client.post(
        "/api/projects/aldoria/hand",
        json={"order": "war", "time": 100.0, "actors": [a, b]},
    )
    assert war.status_code == 201, war.text
    quake = client.post(
        "/api/projects/aldoria/hand",
        json={
            "order": "disaster",
            "time": 150.0,
            "region": 0,
            "disaster": "flood",
            "severity": 0.9,
        },
    )
    assert quake.status_code == 201, quake.text
    events = client.get("/api/projects/aldoria/events?limit=1000").json()["events"]
    ordered = [e for e in events if e["source"] == "dm"]
    assert {e["kind"] for e in ordered} == {"war_declared", "disaster"}
    assert all(e["pinned"] for e in ordered)
    for bad in (
        {"order": "nonsense", "time": 1.0},
        {"order": "war", "time": 1.0, "actors": [a]},
        {"order": "disaster", "time": 1.0},
        {"order": "disaster", "time": 1.0, "region": 0, "severity": 5},
        {"order": "disaster", "time": 1.0, "region": 0, "disaster": "tsunami"},
    ):
        assert client.post("/api/projects/aldoria/hand", json=bad).status_code in {400, 422}
    assert (
        client.post("/api/projects/nope/hand", json={"order": "war", "time": 1.0}).status_code
        == 404
    )


def test_skipped_pinned_events_are_reported_in_the_response_and_the_log(client: TestClient) -> None:
    body = simulated(client, peoples=4)
    a = body["peoples"][0]["id"]
    # pin a late alliance for the first people, then make that people die early
    others = [p["id"] for p in body["peoples"][1:]]
    client.post(
        "/api/projects/aldoria/events", json={"time": 590.0, "kind": "note", "text": "late"}
    )
    ally = client.post(
        "/api/projects/aldoria/events",
        json={"time": 590.5, "kind": "alliance", "actors": [a, others[0]]},
    )
    # whether the alliance applies depends on the world; the response must report any skip
    assert ally.status_code in {201, 409}
    ended = client.post(
        "/api/projects/aldoria/events", json={"time": 120.0, "kind": "extinction", "actors": [a]}
    )
    assert ended.status_code in {201, 409}
    if ended.status_code == 201 and ally.status_code == 201:
        reported = {w["kind"] for w in ended.json()["edit_warnings"]}
        notes = client.get("/api/projects/aldoria/events?kind=note&limit=1000").json()["events"]
        assert ("alliance" in reported) == any("WARNING" in n["rendered"] for n in notes)


# ---- the world at a moment ---------------------------------------------------------------------


def test_world_state_reports_regions_still_in_ruins(client: TestClient) -> None:
    simulated(client, peoples=2)
    disaster: dict[str, Any] = {
        "time": 100.0,
        "kind": "disaster",
        "actors": [],
        "region": 3,
        "payload": {"type": "meteor", "severity": 0.9, "regions": [3], "ruins": {"3": 160.0}},
    }
    assert client.post("/api/projects/aldoria/events", json=disaster).status_code == 201

    def ruin_of_three(time: float) -> float | None:
        ruined = client.get(f"/api/projects/aldoria/state?time={time}").json()["ruined"]
        value: float | None = ruined.get("3")
        return value

    assert ruin_of_three(99.0) is None
    assert ruin_of_three(100.0) == 160.0
    assert ruin_of_three(159.0) == 160.0
    assert ruin_of_three(160.0) is None


def test_world_state_reports_the_scars_standing_at_that_time(client: TestClient) -> None:
    simulated(client, peoples=2)
    scars = {
        "3": {"kind": "lake", "from": 100.0, "until": 160.0, "strength": 1.0},
        "4": {"kind": "rich", "from": 100.0, "until": None, "strength": 0.8},
    }
    disaster: dict[str, Any] = {
        "time": 100.0,
        "kind": "disaster",
        "actors": [],
        "region": 3,
        "payload": {
            "type": "meteor",
            "severity": 0.9,
            "regions": [3, 4],
            "ruins": {"3": 160.0},
            "scars": scars,
        },
    }
    assert client.post("/api/projects/aldoria/events", json=disaster).status_code == 201

    def standing(time: float) -> dict[str, Any]:
        view: dict[str, Any] = client.get(f"/api/projects/aldoria/state?time={time}").json()
        return view["scars"]

    assert standing(99.0) == {}
    assert standing(100.0) == scars
    assert set(standing(159.0)) == {"3", "4"}
    assert standing(160.0) == {"4": scars["4"]}  # (the lake has dried up; ore is for ever)
    assert "4" in standing(5000.0)
    assert "3" not in standing(5000.0)


def test_world_state_at_any_time(client: TestClient) -> None:
    body = simulated(client)
    ids = [p["id"] for p in body["peoples"]]
    start = client.get("/api/projects/aldoria/state?time=0").json()
    assert start["time"] == 0
    assert sorted(start["peoples"]) == sorted(ids)
    assert all(p["alive"] and p["regions"] == 1 for p in start["peoples"].values())
    assert sum(o is not None for o in start["owners"]) == len(ids)
    assert start["wars"] == []

    end = client.get("/api/projects/aldoria/state").json()
    assert end["time"] == body["config"]["end_year"]
    assert sum(o is not None for o in end["owners"]) > len(ids)  # peoples have expanded
    everyone = {
        *ids,
        *(p["id"] for p in client.get("/api/projects/aldoria").json()["derived_peoples"]),
    }
    assert all(o is None or o in everyone for o in end["owners"])
    assert len(end["owners"]) == body["region_count"]
    mid = client.get("/api/projects/aldoria/state?time=300").json()
    assert _claimed(start) <= _claimed(mid)
    for pair in end["alliances"] + end["trade"]:
        assert pair == sorted(pair)
        assert set(pair) <= everyone


def test_world_state_agrees_with_the_event_log(client: TestClient) -> None:
    simulated(client)
    events = client.get("/api/projects/aldoria/events?limit=1000").json()["events"]
    first_war = next(e for e in events if e["kind"] == "war_declared")
    before = client.get(f"/api/projects/aldoria/state?time={first_war['time'] - 0.001}").json()
    during = client.get(f"/api/projects/aldoria/state?time={first_war['time']}").json()
    pair = {first_war["actors"][0], first_war["actors"][1]}
    assert not any({w["aggressor"], w["defender"]} == pair for w in before["wars"])
    assert any({w["aggressor"], w["defender"]} == pair for w in during["wars"])


def test_world_state_rejects_non_finite_times_and_unknown_projects(client: TestClient) -> None:
    make(client)
    assert client.get("/api/projects/aldoria/state?time=nan").status_code == 422
    assert client.get("/api/projects/aldoria/state?time=inf").status_code == 422
    assert client.get("/api/projects/aldoria/state?time=abc").status_code == 422
    assert client.get("/api/projects/nope/state").status_code == 404
    empty = client.get("/api/projects/aldoria/state").json()  # no peoples, no history: all unowned
    assert empty["peoples"] == {}
    assert all(o is None for o in empty["owners"])


def test_relations_summarise_dealings_and_agree_with_the_world_state(client: TestClient) -> None:
    simulated(client)
    body = client.get("/api/projects/aldoria/relations").json()
    state = client.get("/api/projects/aldoria/state").json()
    assert body["relations"]
    wars = {frozenset((w["aggressor"], w["defender"])) for w in state["wars"]}
    assert {frozenset((r["a"], r["b"])) for r in body["relations"] if r["at_war"]} == wars
    allied = {frozenset(pair) for pair in state["alliances"]}
    assert {frozenset((r["a"], r["b"])) for r in body["relations"] if r["allied"]} == allied
    bound = {(v["suzerain"], v["vassal"]) for v in state["vassals"]}
    ruled = {
        (r["suzerain"], r["b"] if r["suzerain"] == r["a"] else r["a"])
        for r in body["relations"]
        if r["suzerain"]
    }
    assert ruled == bound
    some = body["relations"][0]["a"]
    mine = client.get(f"/api/projects/aldoria/relations?people={some}").json()["relations"]
    assert mine
    assert all(some in (r["a"], r["b"]) for r in mine)
    early = client.get("/api/projects/aldoria/relations?time=-1000000").json()
    assert early["relations"] == []


def test_relations_reject_unknown_people_projects_and_bad_times(client: TestClient) -> None:
    make(client)
    assert client.get("/api/projects/aldoria/relations?people=nobody").status_code == 404
    assert client.get("/api/projects/nope/relations").status_code == 404
    assert client.get("/api/projects/aldoria/relations?time=nan").status_code == 422


def test_people_details_hold_highlights_and_relations(client: TestClient) -> None:
    simulated(client)
    people = client.get("/api/projects/aldoria/relations").json()["relations"][0]["a"]
    body = client.get(f"/api/projects/aldoria/peoples/{people}/details").json()
    assert body["people"] == people
    assert body["key_events"]
    assert body["key_events"][0]["kind"] in ("founding", "split", "collapse")  # (how it began)
    assert all(people in e["actors"] for e in body["key_events"])
    assert all(people in (r["a"], r["b"]) for r in body["relations"])
    assert all(e["rendered"] for e in body["key_events"])
    early = client.get(f"/api/projects/aldoria/peoples/{people}/details?time=-1000000").json()
    assert early["key_events"] == []
    assert early["wars"] == []
    assert client.get("/api/projects/aldoria/peoples/nobody/details").status_code == 404
    assert client.get(f"/api/projects/aldoria/peoples/{people}/details?time=nan").status_code == 422


def test_people_details_document_each_war_with_its_name_cause_and_result(
    client: TestClient,
) -> None:
    simulated(client, peoples=10)
    events = client.get("/api/projects/aldoria/events?limit=1000&kind=war_declared").json()[
        "events"
    ]
    assert events, "the sample world should have wars"
    war = events[0]
    fighter = war["actors"][0]
    body = client.get(f"/api/projects/aldoria/peoples/{fighter}/details").json()
    mine = next(w for w in body["wars"] if w["event"] == war["id"])
    assert mine["name"] == war["payload"]["war_name"]
    assert mine["cause_text"]
    assert mine["against"] == war["actors"][1]
    assert mine["started"] == war["time"]
    assert mine["ended"] is None or mine["ended"] >= mine["started"]
    assert [w["started"] for w in body["wars"]] == sorted(w["started"] for w in body["wars"])
    rel = [r for r in body["relations"] if r["at_war"] and r["war_name"]]
    assert all(r["war_cause"] for r in rel)


def _claimed(state: dict[str, Any]) -> int:
    return sum(o is not None for o in state["owners"])


# ---- the browser UI is served -------------------------------------------------------------------


def test_the_ui_is_served_from_the_same_origin(client: TestClient) -> None:
    page = client.get("/")
    assert page.status_code == 200
    assert "<title>Cartulary</title>" in page.text
    for asset, kind in (("main.js", "javascript"), ("lib.js", "javascript"), ("style.css", "css")):
        response = client.get(f"/{asset}")
        assert response.status_code == 200
        assert kind in response.headers["content-type"]
    assert client.get("/api/health").json() == {"status": "ok"}  # the API still wins its own paths
    assert client.get("/no-such-file.js").status_code == 404
    assert client.get("/../pyproject.toml").status_code in {404, 400}


def test_export_is_markdown_with_a_chronicle_and_a_section_per_people(client: TestClient) -> None:
    simulated(client)
    people = client.get("/api/projects/aldoria").json()["peoples"]
    response = client.get("/api/projects/aldoria/export.md")
    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/markdown")
    assert "aldoria-history.md" in response.headers["content-disposition"]
    text = response.text
    assert text.startswith("# ")
    assert "## Chronicle" in text
    for p in people:
        assert f"## {p['name']}" in text
    assert "{people:" not in text
    assert "{region:" not in text
    assert client.get("/api/projects/nope/export.md").status_code == 404


def test_export_sections_carry_what_the_details_page_shows(client: TestClient) -> None:
    simulated(client)
    people = client.get("/api/projects/aldoria").json()["peoples"]
    text = client.get("/api/projects/aldoria/export.md").text
    for heading in ("### Rulers", "### Wars", "### Culture", "### Places"):
        assert heading in text
    seen = {"rulers": 0, "wars": 0, "places": 0}
    for p in people:
        details = client.get(f"/api/projects/aldoria/peoples/{p['id']}/details").json()
        start = text.index(f"\n## {p['name']}\n")
        end = text.find("\n## ", start + 1)
        section = text[start : end if end >= 0 else len(text)]
        for ruler in details["rulers"]:
            assert f"**{ruler['title']}**" in section
            seen["rulers"] += 1
        for war in details["wars"]:
            if war.get("name"):
                assert f"**{war['name']}**" in section
                seen["wars"] += 1
        for place in details["places"]["founded"]:
            assert f"**{place['name']}**" in section
            seen["places"] += 1
    assert all(seen.values()), seen
    assert "{people:" not in text
    assert "{region:" not in text


def test_state_names_each_peoples_culture_and_faith(client: TestClient) -> None:
    simulated(client)
    peoples = client.get("/api/projects/aldoria/state").json()["peoples"]
    cultures = [v["culture"] for v in peoples.values() if v["alive"]]
    assert cultures
    for found in cultures:
        assert found is None or (found["id"] and found["name"])
    assert any(c is not None for c in cultures)
    faiths = [v["faith"] for v in peoples.values()]
    assert all(f is None or (f["id"] and f["name"]) for f in faiths)
    assert any(f is not None for f in faiths), "an 8-people world founds at least one faith"


def test_events_can_be_filtered_to_pinned_ones(client: TestClient) -> None:
    simulated(client)
    base = "/api/projects/aldoria/events"
    assert client.get(f"{base}?pinned=true").json()["total"] == 0
    first = client.get(base).json()["events"][0]
    patched = client.patch(
        f"/api/projects/aldoria/events/{first['id']}",
        json={"patch": {"pinned": True}, "mode": "record"},
    )
    assert patched.status_code == 200, patched.text
    pinned = client.get(f"{base}?pinned=true").json()
    assert pinned["total"] >= 1
    assert all(e["pinned"] for e in pinned["events"])
    total = client.get(base).json()["total"]
    unpinned = client.get(f"{base}?pinned=false&limit=1000").json()
    assert unpinned["total"] == total - pinned["total"]
    assert unpinned["total"] > 0
    assert not any(e["pinned"] for e in unpinned["events"])


def test_events_can_be_limited_to_a_span_of_years(client: TestClient) -> None:
    simulated(client)
    base = "/api/projects/aldoria/events"
    everything = client.get(f"{base}?limit=1000").json()["events"]
    times = sorted(e["time"] for e in everything)
    low, high = times[len(times) // 4], times[len(times) // 2]
    span = client.get(f"{base}?start={low}&end={high}&limit=1000").json()["events"]
    assert span
    assert all(low <= e["time"] <= high for e in span)
    assert len(span) == sum(low <= t <= high for t in times)


def test_export_war_lines_say_who_won_and_where_it_was_decided(client: TestClient) -> None:
    simulated(client)
    text = client.get("/api/projects/aldoria/export.md").text
    wars = [line for line in text.splitlines() if line.startswith("- ") and " — against " in line]
    assert wars
    assert any("victory" in w or "defeat" in w or "stalemate" in w for w in wars)
    assert all("Year" in w or "BE" in w for w in wars)


def test_export_of_an_empty_history_says_so(client: TestClient) -> None:
    make(client)
    assert "_No history yet._" in client.get("/api/projects/aldoria/export.md").text


def test_people_details_list_the_line_of_rulers_and_each_wars_commander(
    client: TestClient,
) -> None:
    simulated(client, peoples=10)
    wars = client.get("/api/projects/aldoria/events?limit=1000&kind=war_ended").json()["events"]
    won = next(e for e in wars if e["payload"].get("winner"))
    winner = won["payload"]["winner"]
    body = client.get(f"/api/projects/aldoria/peoples/{winner}/details").json()
    rulers = body["rulers"]
    assert rulers
    assert rulers[0]["reason"] in ("founding", "secession")
    assert [r["start"] for r in rulers] == sorted(r["start"] for r in rulers)
    assert all(a["end"] == b["start"] for a, b in pairwise(rulers))
    assert all(r["title"] for r in rulers)
    record = next(w for w in body["wars"] if w.get("end_event") == won["id"])
    assert record["commander"]["name"] == won["payload"]["commander"]["name"]
    early = client.get(f"/api/projects/aldoria/peoples/{winner}/details?time=-1000000").json()
    assert early["rulers"] == []


def test_people_details_describe_the_culture_and_who_shares_it(client: TestClient) -> None:
    simulated(client, peoples=10)
    born = client.get("/api/projects/aldoria").json()["derived_peoples"]
    assert born, "the sample world should see peoples born from splits"
    alive = client.get("/api/projects/aldoria/state").json()["peoples"]
    child = next(p for p in born if alive[p["id"]]["alive"])  # (a dead people has no culture)
    body = client.get(f"/api/projects/aldoria/peoples/{child['id']}/details").json()
    culture = body["culture"]
    assert culture["name"]
    assert culture["lineage"][-1]["id"] == culture["id"]
    assert culture["customs"]
    assert child["id"] not in culture["kindred"] + culture["related"]
    history = body["culture_history"]
    assert history
    assert history[0]["reason"] in ("birth", "drift", "founding")
    assert history[-1]["id"] == culture["id"]
    assert history[-1]["end"] is None
    for other in culture["kindred"]:
        theirs = client.get(f"/api/projects/aldoria/peoples/{other}/details").json()["culture"]
        assert theirs["id"] == culture["id"]
        assert child["id"] in theirs["kindred"]
    kin_rows = [r for r in body["relations"] if r["kinship"] > 0]
    assert all(r["kinship"] in (0.5, 1.0) for r in kin_rows)
    early = client.get(f"/api/projects/aldoria/peoples/{child['id']}/details?time=-1000000").json()
    assert early["culture"] is None
    assert early["culture_history"] == []


def test_the_kinship_setting_is_validated_and_survives_a_round_trip(client: TestClient) -> None:
    make(client)
    config = client.get("/api/projects/aldoria").json()["config"]
    assert config["sim"]["culture_affinity"] == 0.3
    config["sim"]["culture_affinity"] = 0.8
    saved = client.put("/api/projects/aldoria/config", json={"config": config})
    assert saved.status_code == 200
    assert saved.json()["config"]["sim"]["culture_affinity"] == 0.8
    config["sim"]["culture_affinity"] = 1.5
    assert client.put("/api/projects/aldoria/config", json={"config": config}).status_code == 400


def test_people_details_describe_the_faith_and_who_shares_or_rivals_it(client: TestClient) -> None:
    simulated(client, peoples=10)
    ids = [p["id"] for p in client.get("/api/projects/aldoria").json()["peoples"]]
    seen_faith = seen_history = False
    for pid in ids:
        body = client.get(f"/api/projects/aldoria/peoples/{pid}/details").json()
        faith = body["faith"]
        if faith is None:
            continue
        seen_faith = True
        assert faith["name"]
        assert faith["lineage"][-1]["id"] == faith["id"]
        assert len(faith["tenets"]) >= 1
        assert pid not in faith["followers"] + faith["heretics"] + faith["unbelievers"]
        for other in faith["followers"]:
            theirs = client.get(f"/api/projects/aldoria/peoples/{other}/details").json()["faith"]
            assert theirs["id"] == faith["id"]
            assert pid in theirs["followers"]
        for other in faith["heretics"]:
            theirs = client.get(f"/api/projects/aldoria/peoples/{other}/details").json()["faith"]
            assert theirs["id"] != faith["id"]
            assert pid in theirs["heretics"]
        history = body["faith_history"]
        assert history
        assert history[-1]["id"] == faith["id"]
        assert history[-1]["end"] is None
        seen_history = True
        assert all(r["bond"] in (-1.0, -0.5, 0.0, 1.0) for r in body["relations"])
        early = client.get(f"/api/projects/aldoria/peoples/{pid}/details?time=-1000000").json()
        assert early["faith"] is None
        assert early["faith_history"] == []
    assert seen_faith
    assert seen_history


def test_the_faith_setting_is_validated_and_survives_a_round_trip(client: TestClient) -> None:
    make(client)
    config = client.get("/api/projects/aldoria").json()["config"]
    assert config["sim"]["faith_effect"] == 0.3
    config["sim"]["faith_effect"] = 0.9
    saved = client.put("/api/projects/aldoria/config", json={"config": config})
    assert saved.status_code == 200
    assert saved.json()["config"]["sim"]["faith_effect"] == 0.9
    config["sim"]["faith_effect"] = -0.1
    assert client.put("/api/projects/aldoria/config", json={"config": config}).status_code == 400


def test_state_lists_the_places_of_each_region_and_details_agree(client: TestClient) -> None:
    simulated(client, peoples=10)
    state = client.get("/api/projects/aldoria/state").json()
    places = state["places"]
    assert places, "the sample world should have named places"
    flat = [p for found in places.values() for p in found]
    assert len({p["id"] for p in flat}) == len(flat)
    for region, found in places.items():
        assert all(p["region"] == int(region) for p in found)
        assert all(
            p["fell"] is None or p["cause"] in ("war", "disaster", "abandonment") for p in found
        )
    assert any(p["kind"] == "capital" for p in flat)
    for pid in state["peoples"]:
        details = client.get(f"/api/projects/aldoria/peoples/{pid}/details").json()["places"]
        held = {p["id"] for p in details["held"]}
        owned = {r for r, owner in enumerate(state["owners"]) if owner == pid}
        assert held == {p["id"] for p in flat if p["region"] in owned and p["fell"] is None}
        assert all(p["fell"] is None for p in details["held"])
        assert all(p["fell"] is not None for p in details["ruins"])
        assert all(
            f["fell"] is None or f["cause"] is None or f["fell"] >= f["founded"]
            for f in details["founded"]
        )
    early = client.get("/api/projects/aldoria/state?time=-1000000").json()
    assert early["places"] == {}


def test_a_place_shows_in_its_regions_history(client: TestClient) -> None:
    simulated(client, peoples=6)
    events = client.get("/api/projects/aldoria/events?kind=place&limit=1000").json()["events"]
    assert events
    found = next(e for e in events if e["payload"]["action"] == "found")
    story = client.get(f"/api/projects/aldoria/events?region={found['region']}&limit=1000").json()
    assert found["id"] in [e["id"] for e in story["events"]]
    assert found["payload"]["place"]["name"]


def test_new_projects_use_the_newest_layout_and_regions_report_barriers(
    client: TestClient,
) -> None:
    make(client)
    config = client.get("/api/projects/aldoria").json()["config"]
    assert config["layout_version"] == 3
    regions = client.get("/api/projects/aldoria/regions").json()["regions"]
    for region in regions:
        assert set(region["barriers"]) == {str(n) for n in region["neighbors"]}
        assert all(0.0 <= v <= 1.0 for v in region["barriers"].values())


def test_switching_the_region_layout_needs_consent_once_history_exists(
    client: TestClient,
) -> None:
    make(client)
    wall = [{"x": 25, "y": y, "terrain": "mountain"} for y in range(3, 33)]
    walled = client.put("/api/projects/aldoria/terrain-corrections", json={"corrections": wall})
    assert walled.status_code == 200, walled.text  # no history yet, so no consent needed
    fill = client.post("/api/projects/aldoria/peoples/fill", json={"count": 6})
    assert fill.status_code == 200
    assert client.post("/api/projects/aldoria/simulate").status_code == 200
    config = client.get("/api/projects/aldoria").json()["config"]
    config["layout_version"] = 1
    refused = client.put("/api/projects/aldoria/config", json={"config": config})
    assert refused.status_code == 400
    assert "discard_history" in refused.json()["detail"]
    allowed = client.put(
        "/api/projects/aldoria/config", json={"config": config, "discard_history": True}
    )
    assert allowed.status_code == 200
    assert allowed.json()["config"]["layout_version"] == 1
    assert allowed.json()["event_count"] == 0


def test_a_river_shows_up_as_a_barrier_on_the_regions_endpoint(client: TestClient) -> None:
    make(client)
    river = [{"x": 25, "y": y, "terrain": "water"} for y in range(3, 30)]
    assert (
        client.put(
            "/api/projects/aldoria/terrain-corrections", json={"corrections": river}
        ).status_code
        == 200
    )
    regions = client.get("/api/projects/aldoria/regions").json()["regions"]
    assert any(v > 0 for r in regions for v in r["barriers"].values())


def test_regions_report_their_value_and_the_setting_is_validated(client: TestClient) -> None:
    make(client)
    regions = client.get("/api/projects/aldoria/regions").json()["regions"]
    assert all(r["value"] >= 1.0 for r in regions)
    assert any(r["value"] > 1.0 for r in regions)
    config = client.get("/api/projects/aldoria").json()["config"]
    assert config["sim"]["land_value"] == 0.3
    config["sim"]["land_value"] = 0.0
    assert client.put("/api/projects/aldoria/config", json={"config": config}).status_code == 200
    regions = client.get("/api/projects/aldoria/regions").json()["regions"]
    assert {r["value"] for r in regions} == {1.0}
    config["sim"]["land_value"] = 1.5
    assert client.put("/api/projects/aldoria/config", json={"config": config}).status_code == 400


def test_eras_are_served_and_appear_in_the_export(client: TestClient) -> None:
    simulated(client)
    eras = client.get("/api/projects/aldoria/eras").json()["eras"]
    assert eras[0]["name"] == "the Dawn Age"
    assert all(
        "{people:" not in str(e["legend"]) and "{region:" not in str(e["legend"]) for e in eras
    )
    assert [e["start"] for e in eras] == sorted(e["start"] for e in eras)
    text = client.get("/api/projects/aldoria/export.md").text
    if len(eras) > 1:
        assert "## Ages" in text
        assert str(eras[1]["name"])[:1].upper() + str(eras[1]["name"])[1:] in text
    assert client.get("/api/projects/nope/eras").status_code == 404


def test_a_place_can_be_renamed_over_the_api(client: TestClient) -> None:
    simulated(client)
    events = client.get("/api/projects/aldoria/events?kind=place&limit=1000").json()["events"]
    found = next(e for e in events if e["payload"].get("action") == "found")
    place = found["payload"]["place"]
    done = client.post(
        "/api/projects/aldoria/rename",
        json={"kind": "place", "id": place["id"], "name": "Renamed Hold"},
    )
    assert done.status_code == 200, done.text
    text = client.get("/api/projects/aldoria/export.md").text
    assert "Renamed Hold" in text
    assert place["name"] not in text
    clash = client.post(
        "/api/projects/aldoria/rename",
        json={"kind": "place", "id": place["id"], "name": "{people:x}"},
    )
    assert clash.status_code == 400
    assert "{people:x}" not in clash.text  # (errors never echo what was sent)
    missing = client.post(
        "/api/projects/aldoria/rename", json={"kind": "faith", "id": "fai-none", "name": "X"}
    )
    assert missing.status_code == 400
    assert (
        client.post(
            "/api/projects/nope/rename", json={"kind": "war", "id": "a", "name": "b"}
        ).status_code
        == 404
    )


def test_events_can_report_which_regions_the_chosen_ones_touch(client: TestClient) -> None:
    simulated(client)
    base = "/api/projects/aldoria/events"
    assert "touched" not in client.get(base).json()
    everything = client.get(f"{base}?touched=true&limit=1").json()
    assert everything["touched"]
    assert all(v >= 1 for v in everything["touched"].values())
    region = int(next(iter(everything["touched"])))
    only = client.get(f"{base}?touched=true&region={region}&limit=1").json()
    assert only["total"] == only["touched"][str(region)]  # (every chosen event touches it)
    none = client.get(f"{base}?touched=true&start=1e9").json()
    assert none["touched"] == {}


def test_compare_shows_the_current_history_beside_a_re_rolled_one_and_saves_nothing(
    client: TestClient,
) -> None:
    simulated(client)
    before = client.get("/api/projects/aldoria/events?limit=1000").json()
    response = client.post("/api/projects/aldoria/compare", json={"variant": 5})
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["variant"] == 5
    for side in ("current", "alternate"):
        stats = body[side]
        assert stats["events"] > 0
        assert set(stats["counts"]) >= {
            "wars",
            "alliances",
            "peoples lost",
            "vassalages",
            "key figures",
        }
        assert stats["alive"] == sum(1 for p in stats["peoples"] if p["alive"])
        assert all(0.0 <= p["share"] <= 1.0 for p in stats["peoples"])
    assert [p["id"] for p in body["current"]["peoples"]][:8] == [
        p["id"] for p in body["alternate"]["peoples"]
    ][:8]  # (the same peoples line up)
    assert body["current"]["events"] != body["alternate"]["events"] or (
        body["current"]["counts"] != body["alternate"]["counts"]
    )
    after = client.get("/api/projects/aldoria/events?limit=1000").json()
    assert after == before, "comparing must not change the saved history"
    again = client.post("/api/projects/aldoria/compare", json={"variant": 5}).json()
    assert again == body, "the same variant gives the same other timeline"
    assert client.post("/api/projects/aldoria/compare", json={}).status_code == 422
    assert client.post("/api/projects/nope/compare", json={"variant": 1}).status_code == 404


def test_a_variant_keeps_the_past_changes_the_future_and_saves_nothing(
    client: TestClient,
) -> None:
    simulated(client)
    base = "/api/projects/aldoria"
    before = client.get(f"{base}/events?limit=1000").json()
    config = client.get(base).json()["config"]
    start, end = config["start_year"], config["end_year"]
    cut = start + (end - start) / 2

    def variant(n: int, time: float | None = None) -> dict[str, Any]:
        body: dict[str, Any] = {"from_time": cut, "variant": n}
        if time is not None:
            body["time"] = time
        response = client.post(f"{base}/variant-state", json=body)
        assert response.status_code == 200, response.text
        result: dict[str, Any] = response.json()
        return result

    early = variant(3, cut - 1)
    real_early = client.get(f"{base}/state", params={"time": cut - 1}).json()
    assert early["owners"] == real_early["owners"], "the past before the freeze is the real one"
    assert early["variant"] == 3
    assert early["from_time"] == cut
    assert early["end_year"] == end
    assert early["stats"]["events"] > 0
    assert set(early) >= set(real_early)

    finals = [variant(n)["owners"] for n in range(1, 6)]
    real_end = client.get(f"{base}/state").json()["owners"]
    assert any(owners != real_end for owners in finals), "some variant differs after the freeze"
    assert variant(2) == variant(2), "the same variant is the same future (and cache is neutral)"
    assert client.get(f"{base}/events?limit=1000").json() == before, "previews save nothing"

    chosen = variant(4)
    kept = client.post(f"{base}/reroll", json={"from_time": cut, "variant": 4})
    assert kept.status_code == 200, kept.text
    assert client.get(f"{base}/state").json()["owners"] == chosen["owners"], (
        "Keep saves the preview"
    )
    # the saved history changed, so an old cache entry cannot be served for the new one
    assert variant(4)["stats"]["events"] > 0

    assert client.post(f"{base}/variant-state", json={"variant": 1}).status_code == 422
    assert (
        client.post(f"{base}/variant-state", json={"from_time": 1e13, "variant": 1}).status_code
        == 422
    )
    assert (
        client.post(
            "/api/projects/nope/variant-state", json={"from_time": 0, "variant": 1}
        ).status_code
        == 404
    )


def test_the_export_groups_the_chronicle_by_age_and_ends_with_a_gazetteer(
    client: TestClient,
) -> None:
    simulated(client)
    text = client.get("/api/projects/aldoria/export.md").text
    eras = client.get("/api/projects/aldoria/eras").json()["eras"]
    if len(eras) > 1:
        start = text.index("## Chronicle")
        chronicle = text[start : text.index("\n## ", start + 5)]
        assert chronicle.count("\n### ") == len(eras)
    assert "## Gazetteer" in text
    gazetteer = text[text.index("## Gazetteer") :]
    assert "held by" in gazetteer
    assert "{region:" not in text


def test_the_print_page_is_html_that_never_lets_a_name_inject_markup(client: TestClient) -> None:
    simulated(client)
    people = client.get("/api/projects/aldoria").json()["peoples"][0]
    renamed = client.patch(
        f"/api/projects/aldoria/peoples/{people['id']}", json={"name": "<b>Ash & Co</b>"}
    )
    assert renamed.status_code in (200, 400)
    response = client.get("/api/projects/aldoria/print.html")
    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/html")
    page = response.text
    assert page.startswith("<!doctype html>")
    assert "<h1>" in page
    assert "<script" not in page.lower()
    if renamed.status_code == 200:
        assert "<b>Ash" not in page
        assert "&lt;b&gt;Ash &amp; Co&lt;/b&gt;" in page
    assert client.get("/api/projects/nope/print.html").status_code == 404


def test_details_carry_an_epithet_and_tales_and_the_export_repeats_them(client: TestClient) -> None:
    simulated(client, peoples=8)
    people = client.get("/api/projects/aldoria").json()["peoples"]
    text = client.get("/api/projects/aldoria/export.md").text
    epithets = tales = 0
    for p in people:
        details = client.get(f"/api/projects/aldoria/peoples/{p['id']}/details").json()
        assert "epithet" in details
        assert isinstance(details["myths"], list)
        if details["epithet"]:
            epithets += 1
            assert details["epithet"]["epithet"] in text
            assert details["epithet"]["because"]
        for tale in details["myths"]:
            tales += 1
            assert "{people:" not in tale["text"]
            assert tale["war"] in text
    assert epithets > 0, "an 8-people world earns somebody an epithet"
    assert tales > 0


def test_markdown_to_html_escapes_everything_a_name_can_carry() -> None:
    from cartulary.history import markdown_to_html

    page = markdown_to_html(
        '# <script>alert(1)</script> & "Co"\n\n'
        "- **<img src=x onerror=y>** — _a <b>name</b>_ & more\n"
        "## **bold** heading\n",
        "<title>x</title>",
    )
    assert "<script>" not in page
    assert "<img" not in page
    assert "&lt;script&gt;alert(1)&lt;/script&gt; &amp; &quot;Co&quot;" in page
    assert "<strong>&lt;img src=x onerror=y&gt;</strong>" in page
    assert "<em>a &lt;b&gt;name&lt;/b&gt;</em>" in page
    assert "<h2><strong>bold</strong> heading</h2>" in page
    assert "<title>&lt;title&gt;x&lt;/title&gt;</title>" in page
    assert page.count("<ul>") == page.count("</ul>") == 1


def _picture(width: int = 40, height: int = 30) -> bytes:
    """A picture in non-default colours: a teal sea with a rust-coloured island."""
    from io import BytesIO

    from PIL import Image

    img = Image.new("RGB", (width, height), (0, 128, 128))
    for x in range(8, width - 8):
        for y in range(6, height - 6):
            img.putpixel((x, y), (160, 82, 45))
    buf = BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()


def test_a_picture_is_read_by_the_palette_the_dm_gives(client: TestClient) -> None:
    files = {"map": ("m.png", _picture(), "image/png")}
    palette = '{"water": "#008080", "plains": "#a0522d"}'
    shown = client.post("/api/map-preview", data={"palette": palette}, files=files)
    assert shown.status_code == 200, shown.text
    rows = shown.json()["rows"]
    legend = {name: ch for ch, name in shown.json()["legend"].items()}
    assert set("".join(rows)) == {legend["water"], legend["plains"]}
    guess = client.post("/api/map-preview", files=files).json()["rows"]
    assert guess != rows  # (the default palette reads these colours as something else)
    made = client.post(
        "/api/projects",
        data={"slug": "teal", "name": "Teal", "palette": palette},
        files=files,
    )
    assert made.status_code == 201, made.text
    terrain = client.get("/api/projects/teal/terrain").json()
    assert terrain["rows"] == rows
    assert made.json()["config"]["palette"] == {"water": "#008080", "plains": "#a0522d"}


def test_detail_sets_how_finely_a_picture_is_read(client: TestClient) -> None:
    files = {"map": ("m.png", _picture(80, 60), "image/png")}
    coarse = client.post("/api/map-preview", data={"detail": "20"}, files=files).json()
    assert max(coarse["width"], coarse["height"]) == 20
    made = client.post(
        "/api/projects", data={"slug": "coarse", "name": "C", "detail": "40"}, files=files
    )
    assert made.status_code == 201, made.text
    assert client.get("/api/projects/coarse/terrain").json()["width"] == 40


def test_bad_palettes_are_refused(client: TestClient) -> None:
    files = {"map": ("m.png", _picture(), "image/png")}
    for palette in ("nope", "[1]", '{"lava": "#ff0000"}', '{"water": "blue"}', '{"water": 5}'):
        response = client.post("/api/map-preview", data={"palette": palette}, files=files)
        assert response.status_code == 400, palette


def test_the_sea_range_follows_the_size_of_a_new_map(client: TestClient) -> None:
    files = {"map": ("m.png", _picture(80, 60), "image/png")}
    small = client.post("/api/projects", data={"slug": "small", "name": "S"}, files=files)
    assert small.status_code == 201
    sim = small.json()["config"]["sim"]
    assert sim["sea_range"] == 8.0
    assert sim["sea_bridge"] == 32.0


def test_a_saved_picture_can_be_read_again_with_a_new_palette(client: TestClient) -> None:
    files = {"map": ("m.png", _picture(), "image/png")}
    made = client.post("/api/projects", data={"slug": "again", "name": "Again"}, files=files)
    assert made.status_code == 201, made.text
    before = client.get("/api/projects/again/terrain").json()["rows"]
    palette = {"water": "#008080", "plains": "#a0522d"}
    shown = client.post("/api/projects/again/map-reading", json={"detail": 256, "palette": palette})
    assert shown.status_code == 200, shown.text
    assert shown.json()["rows"] != before
    assert client.get("/api/projects/again/terrain").json()["rows"] == before  # nothing saved
    bad_readings: list[dict[str, object]] = [
        {"detail": 4, "palette": {}},
        {"detail": 256, "palette": {"lava": "#ff0000"}},
        {"detail": 256, "palette": {"water": "blue"}},
    ]
    for bad in bad_readings:
        assert client.post("/api/projects/again/map-reading", json=bad).status_code in (400, 422)
    assert client.post("/api/projects/nope/map-reading", json={"detail": 64}).status_code == 404
    config = {**made.json()["config"], "palette": palette}
    saved = client.put("/api/projects/again/config", json={"config": config})
    assert saved.status_code == 200, saved.text
    assert client.get("/api/projects/again/terrain").json()["rows"] == shown.json()["rows"]


def test_a_new_detail_clears_corrections_whose_cells_moved(client: TestClient) -> None:
    files = {"map": ("m.png", _picture(80, 60), "image/png")}
    made = client.post("/api/projects", data={"slug": "moved", "name": "M"}, files=files)
    assert made.status_code == 201, made.text
    painted = client.put(
        "/api/projects/moved/terrain-corrections",
        json={"corrections": [{"x": 3, "y": 3, "terrain": "mountain"}]},
    )
    assert painted.status_code == 200, painted.text
    config = {**painted.json()["config"], "max_dimension": 40}
    saved = client.put("/api/projects/moved/config", json={"config": config})
    assert saved.status_code == 200, saved.text
    assert saved.json()["config"]["terrain_overrides"] == []
    assert client.get("/api/projects/moved/terrain").json()["width"] == 40


def test_detail_above_the_picture_size_keeps_corrections_and_palette_only_keeps_them(
    client: TestClient,
) -> None:
    files = {"map": ("m.png", _picture(80, 60), "image/png")}
    client.post("/api/projects", data={"slug": "same", "name": "S", "detail": "128"}, files=files)
    painted = client.put(
        "/api/projects/same/terrain-corrections",
        json={"corrections": [{"x": 3, "y": 3, "terrain": "mountain"}]},
    ).json()
    config = {**painted["config"], "max_dimension": 512}  # 80x60 is already below both caps
    kept = client.put("/api/projects/same/config", json={"config": config}).json()
    assert len(kept["config"]["terrain_overrides"]) == 1
    config = {**kept["config"], "palette": {"water": "#008080"}}
    kept = client.put("/api/projects/same/config", json={"config": config}).json()
    assert len(kept["config"]["terrain_overrides"]) == 1


def test_re_reading_a_picture_with_history_needs_the_guard(client: TestClient) -> None:
    files = {"map": ("m.png", _picture(80, 60), "image/png")}
    client.post("/api/projects", data={"slug": "hist", "name": "H"}, files=files)
    client.post("/api/projects/hist/peoples/fill", json={"count": 3})
    assert client.post("/api/projects/hist/simulate").status_code == 200
    summary = client.get("/api/projects/hist").json()
    assert summary["event_count"] > 0
    config = {**summary["config"], "palette": {"plains": "#008080"}}  # (the sea now reads as land)
    refused = client.put("/api/projects/hist/config", json={"config": config})
    assert refused.status_code == 400
    assert "discard_history" in refused.text
    forced = client.put(
        "/api/projects/hist/config", json={"config": config, "discard_history": True}
    )
    assert forced.status_code == 200, forced.text
    assert forced.json()["event_count"] == 0


def test_a_palette_is_suggested_from_a_pictures_colours(client: TestClient) -> None:
    files = {"map": ("m.png", _picture(), "image/png")}
    suggested = client.post("/api/map-palette", files=files)
    assert suggested.status_code == 200, suggested.text
    # the teal sea is nearest the default water, the rust island nearest the mountain colour
    assert set(suggested.json()) == {"water", "mountain"}
    assert suggested.json()["water"] == "#008080"
    assert suggested.json()["mountain"] == "#a0522d"
    made = client.post("/api/projects", data={"slug": "sug", "name": "Sug"}, files=files)
    assert made.status_code == 201
    assert client.get("/api/projects/sug/map-palette").json() == suggested.json()
    assert client.get("/api/projects/nope/map-palette").status_code == 404
    junk = {"map": ("m.png", b"not a picture", "image/png")}
    assert client.post("/api/map-palette", files=junk).status_code == 400


def _river_picture() -> bytes:
    """A 160 x 120 plains picture with a 1 px river down column 81 (lost when it is shrunk)."""
    from io import BytesIO

    from PIL import Image

    from cartulary.mapgrid import DEFAULT_PALETTE, Terrain

    img = Image.new("RGB", (160, 120), DEFAULT_PALETTE[Terrain.PLAINS])
    for y in range(120):
        img.putpixel((81, y), DEFAULT_PALETTE[Terrain.WATER])
    buf = BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()


def test_thin_rivers_can_be_kept_when_a_picture_is_shrunk(client: TestClient) -> None:
    files = {"map": ("r.png", _river_picture(), "image/png")}

    def watery(terrain: dict[str, Any]) -> bool:
        water = next(ch for ch, name in terrain["legend"].items() if name == "water")
        return any(water in row for row in terrain["rows"])

    lost = client.post("/api/map-preview", data={"detail": "40"}, files=files).json()
    kept = client.post(
        "/api/map-preview", data={"detail": "40", "keep_rivers": "true"}, files=files
    ).json()
    assert not watery(lost)
    assert watery(kept)
    made = client.post(
        "/api/projects",
        data={"slug": "river", "name": "R", "detail": "40", "keep_rivers": "true"},
        files=files,
    )
    assert made.status_code == 201, made.text
    assert made.json()["config"]["keep_rivers"] is True
    assert watery(client.get("/api/projects/river/terrain").json())
    plain = client.post(
        "/api/projects", data={"slug": "dry", "name": "D", "detail": "40"}, files=files
    )
    assert plain.json()["config"]["keep_rivers"] is False  # (off unless asked for)
    again = client.post(
        "/api/projects/dry/map-reading", json={"detail": 40, "keep_rivers": True}
    ).json()
    assert watery(again)
    assert not watery(client.get("/api/projects/dry/terrain").json())  # nothing saved


def _road_picture() -> bytes:
    """A 120 x 120 plains picture with a red road along row 60."""
    from io import BytesIO

    from PIL import Image

    from cartulary.mapgrid import DEFAULT_PALETTE, Terrain

    img = Image.new("RGB", (120, 120), DEFAULT_PALETTE[Terrain.PLAINS])
    for x in range(120):
        img.putpixel((x, 60), (200, 40, 40))
    buf = BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()


def _road_cells(payload: dict[str, Any]) -> int:
    return sum(count for value, count in payload["roads_rle"] if value == 1)


def test_roads_are_read_from_a_picture_and_saved_with_the_project(client: TestClient) -> None:
    files = {"map": ("r.png", _road_picture(), "image/png")}
    plain = client.post("/api/map-preview", data={"detail": "60"}, files=files).json()
    assert "roads_rle" not in plain  # (none are read unless a road colour is given)
    seen = client.post(
        "/api/map-preview", data={"detail": "60", "road_color": "#c82828"}, files=files
    ).json()
    assert _road_cells(seen) == 60  # one row of the 60 cells across

    made = client.post(
        "/api/projects",
        data={
            "slug": "roads",
            "name": "R",
            "detail": "60",
            "target_cells_per_region": "100",
            "road_color": "#c82828",
        },
        files=files,
    )
    assert made.status_code == 201, made.text
    assert made.json()["config"]["road_color"] == "#c82828"
    roads = client.get("/api/projects/roads/roads").json()
    assert _road_cells(roads) == 60
    assert roads["links"]  # (the road runs through several regions)
    again = client.post(
        "/api/projects/roads/map-reading", json={"detail": 60, "road_color": "#c82828"}
    ).json()
    assert _road_cells(again) == 60
    assert client.get("/api/projects/roads/terrain").status_code == 200  # (terrain unaffected)


def test_a_road_colour_that_matches_the_whole_picture_is_refused(client: TestClient) -> None:
    files = {"map": ("r.png", _road_picture(), "image/png")}
    from cartulary.mapgrid import DEFAULT_PALETTE, Terrain

    r, g, b = DEFAULT_PALETTE[Terrain.PLAINS]
    plains = f"#{r:02x}{g:02x}{b:02x}"
    refused = client.post(
        "/api/map-preview", data={"detail": "60", "road_color": plains}, files=files
    )
    assert refused.status_code == 400
    assert "too much" in refused.json()["detail"]


def test_the_dm_lays_and_clears_roads_and_the_history_stays(client: TestClient) -> None:
    simulated(client)
    before = client.get("/api/projects/aldoria").json()
    assert client.get("/api/projects/aldoria/roads").json()["links"] == []
    edits = [{"x": x, "y": 3, "road": True} for x in range(12)]
    saved = client.put("/api/projects/aldoria/roads", json={"road_color": None, "edits": edits})
    assert saved.status_code == 200, saved.text
    assert saved.json()["event_count"] == before["event_count"]  # (the history is kept)
    assert saved.json()["layout_status"] == before["layout_status"]
    assert _road_cells(client.get("/api/projects/aldoria/roads").json()) == 12
    cleared = client.put(
        "/api/projects/aldoria/roads",
        json={"road_color": None, "edits": [*edits, *({**e, "road": False} for e in edits)]},
    )
    assert cleared.status_code == 200
    assert _road_cells(client.get("/api/projects/aldoria/roads").json()) == 0


def test_eraser_passes_over_bare_ground_leave_no_edits_behind(client: TestClient) -> None:
    make(client)
    url = "/api/projects/aldoria/roads"
    erased = [{"x": x, "y": 3, "road": False} for x in range(10)]
    saved = client.put(url, json={"edits": erased})
    assert saved.status_code == 200, saved.text
    assert saved.json()["config"]["road_edits"] == []  # (nothing there to clear)
    laid = [{"x": x, "y": 3, "road": True} for x in range(10)]
    both = client.put(url, json={"edits": [*laid, {"x": 0, "y": 3, "road": False}]}).json()
    assert len(both["config"]["road_edits"]) == 9  # (one cell laid then cleared)


def test_a_new_grid_size_clears_road_edits_with_the_corrections(client: TestClient) -> None:
    make(client)
    client.put("/api/projects/aldoria/roads", json={"edits": [{"x": 40, "y": 30, "road": True}]})
    config = client.get("/api/projects/aldoria").json()["config"]
    assert config["road_edits"]
    config["max_dimension"] = 20
    resized = client.put("/api/projects/aldoria/config", json={"config": config})
    assert resized.status_code == 200, resized.text
    assert resized.json()["config"]["road_edits"] == []


def test_bad_road_requests_are_refused(client: TestClient) -> None:
    make(client)
    url = "/api/projects/aldoria/roads"
    assert client.put(url, json={"road_color": "red", "edits": []}).status_code == 400
    assert client.put(url, json={"edits": [{"x": -1, "y": 0, "road": True}]}).status_code == 400
    assert client.put(url, json={"edits": [{"x": 0, "y": 0}]}).status_code == 400
    outside = client.put(url, json={"edits": [{"x": 9999, "y": 0, "road": True}]})
    assert outside.status_code == 400
    assert "outside" in outside.json()["detail"]
    assert client.get(url).json()["road_color"] is None  # (nothing was saved)
    config = client.get("/api/projects/aldoria").json()["config"]
    config["road_edits"] = [{"x": 9999, "y": 0, "road": True}]
    assert client.put("/api/projects/aldoria/config", json={"config": config}).status_code == 400
    assert client.get(url).status_code == 200  # (the bad edit was not saved there either)
    assert client.get("/api/projects/nope/roads").status_code == 404


def test_the_ui_files_are_revalidated_on_every_load(client: TestClient) -> None:
    for path in ("/", "/planet.js", "/main.js"):
        response = client.get(path)
        assert response.status_code == 200
        assert response.headers["cache-control"] == "no-cache"
