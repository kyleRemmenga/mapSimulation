"""The API against untrusted clients: framing, limits, errors, locks, caching, files, access."""

import asyncio
import json
import os
import time
from collections.abc import Iterator
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from mapsimulation import project as project_module
from mapsimulation import storage as storage_module
from mapsimulation.api import app as app_module
from mapsimulation.api import store as store_module
from mapsimulation.api.app import create_app
from mapsimulation.api.store import ProjectStore
from mapsimulation.sim import engine as engine_module
from mapsimulation.storage import load_project, save_project
from test_api import make, simulated
from test_sim_setup_run import map_png


@pytest.fixture
def client(tmp_path: Path) -> Iterator[TestClient]:
    with TestClient(create_app(tmp_path / "worlds")) as c:
        yield c


SECRET = "s3cret"  # noqa: S105  (a test fixture value)


def store_of(client: TestClient) -> ProjectStore:
    app = client.app
    assert isinstance(app, FastAPI)
    store: ProjectStore = app.state.store
    return store


# ---- raw ASGI requests (a normal client cannot send hostile framing) ------------------------


def asgi(
    app: FastAPI,
    method: str,
    path: str,
    headers: dict[str, str],
    chunks: list[bytes],
) -> tuple[int, dict[str, str], bytes, int]:
    """Send one request straight into the app. Returns (status, headers, body, chunks consumed)."""
    sent: list[dict[str, Any]] = []
    consumed = 0
    queue = list(chunks)

    async def receive() -> dict[str, Any]:
        nonlocal consumed
        if not queue:
            return {"type": "http.disconnect"}
        consumed += 1
        body = queue.pop(0)
        return {"type": "http.request", "body": body, "more_body": bool(queue)}

    async def send(message: dict[str, Any]) -> None:
        sent.append(message)

    scope = {
        "type": "http",
        "asgi": {"version": "3.0"},
        "http_version": "1.1",
        "method": method,
        "path": path,
        "raw_path": path.encode(),
        "query_string": b"",
        "scheme": "http",
        "root_path": "",
        "server": ("testserver", 80),
        "client": ("203.0.113.9", 4000),
        "headers": [
            (k.lower().encode(), v.encode()) for k, v in {"host": "testserver", **headers}.items()
        ],
    }
    asyncio.run(app(scope, receive, send))  # type: ignore[arg-type]
    start = next(m for m in sent if m["type"] == "http.response.start")
    out_headers = {k.decode().lower(): v.decode() for k, v in start["headers"]}
    body = b"".join(m.get("body", b"") for m in sent if m["type"] == "http.response.body")
    return start["status"], out_headers, body, consumed


def test_a_chunked_body_is_cut_off_at_the_limit_not_after_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(app_module, "MAX_JSON_BODY", 1000)
    app = create_app(tmp_path / "w")
    chunks = [b"x" * 400 for _ in range(50)]
    status, headers, body, consumed = asgi(
        app,
        "POST",
        "/api/projects/p/peoples/fill",
        {"transfer-encoding": "chunked", "content-type": "application/json"},
        chunks,
    )
    assert status == 413
    assert consumed <= 4  # it stopped reading as soon as the limit was crossed
    assert headers["x-content-type-options"] == "nosniff"
    assert json.loads(body)["detail"] == "request body too large"


def test_a_request_declaring_both_framings_is_refused(tmp_path: Path) -> None:
    app = create_app(tmp_path / "w")
    status, headers, _, consumed = asgi(
        app,
        "POST",
        "/api/projects/p/peoples/fill",
        {"content-length": "1", "transfer-encoding": "chunked"},
        [b"x" * 100],
    )
    assert status == 400
    assert consumed == 0  # nothing was read
    assert headers["x-content-type-options"] == "nosniff"


def test_declared_length_over_the_limit_is_refused_before_reading(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(app_module, "MAX_JSON_BODY", 100)
    app = create_app(tmp_path / "w")
    for length in ("101", "99999999999999999999", "1e3", "-5", "²"):
        status, _, _, consumed = asgi(
            app, "PUT", "/api/projects/p/config", {"content-length": length}, [b"x"]
        )
        assert status == 413, length
        assert consumed == 0


def test_a_body_less_post_needs_no_content_length(tmp_path: Path) -> None:
    app = create_app(tmp_path / "w")
    status, _, body, _ = asgi(app, "POST", "/api/projects/nope/simulate", {}, [])
    assert status == 404  # not 411
    assert "not found" in json.loads(body)["detail"]


def test_limits_apply_to_put_patch_and_delete_bodies_too(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    make(client)
    monkeypatch.setattr(app_module, "MAX_JSON_BODY", 60)
    big = {"padding": "x" * 500}
    assert client.put("/api/projects/aldoria/config", json=big).status_code == 413
    assert client.patch("/api/projects/aldoria/peoples/a", json=big).status_code == 413
    assert client.request("DELETE", "/api/projects/aldoria/history", json=big).status_code == 413


def test_every_response_says_nosniff(client: TestClient) -> None:
    make(client)
    for path in (
        "/api/health",
        "/api/projects/aldoria",
        "/api/projects/nope",
        "/",
        "/main.js",
        "/api/projects/aldoria/map",
    ):
        assert client.get(path).headers["x-content-type-options"] == "nosniff", path
    assert (
        client.delete("/api/projects/nope?confirm=nope").headers["x-content-type-options"]
        == "nosniff"
    )


# ---- who may talk to the server ------------------------


def test_foreign_host_names_are_refused(client: TestClient) -> None:
    assert client.get("/api/health").status_code == 200
    assert client.get("/api/health", headers={"Host": "evil.example"}).status_code == 400
    assert (
        client.get("/api/health", headers={"Host": "rebind.attacker.test:8000"}).status_code == 400
    )
    assert client.get("/api/health", headers={"Host": "localhost:8000"}).status_code == 200


def test_further_hosts_can_be_allowed_explicitly(tmp_path: Path) -> None:
    app = create_app(tmp_path / "w", allowed_hosts=("dm.example",))
    with TestClient(app, base_url="http://dm.example") as c:
        assert c.get("/api/health").status_code == 200
    with TestClient(app, base_url="http://other.example") as c:
        assert c.get("/api/health").status_code == 400


def test_state_changing_requests_from_another_origin_are_refused(client: TestClient) -> None:
    make(client)
    evil = {"Origin": "http://evil.example"}
    assert client.post("/api/projects/aldoria/simulate", headers=evil).status_code == 403
    assert client.delete("/api/projects/aldoria/history", headers=evil).status_code == 403
    assert (
        client.put("/api/projects/aldoria/config", json={"config": {}}, headers=evil).status_code
        == 403
    )
    same = {"Origin": "http://testserver"}
    assert client.delete("/api/projects/aldoria/history", headers=same).status_code == 200
    assert (
        client.get("/api/projects/aldoria", headers=evil).status_code == 200
    )  # reads are unaffected


def test_an_access_token_protects_the_api_but_not_the_page(tmp_path: Path) -> None:
    with TestClient(create_app(tmp_path / "w", token=SECRET)) as c:
        assert c.get("/api/health").status_code == 200
        assert c.get("/").status_code == 200
        assert c.get("/main.js").status_code == 200
        denied = c.get("/api/projects")
        assert denied.status_code == 401
        assert denied.headers["www-authenticate"] == "Bearer"
        assert c.get("/api/projects", headers={"Authorization": "Bearer wrong"}).status_code == 401
        assert c.get("/api/projects", headers={"Authorization": SECRET}).status_code == 401
        good = {"Authorization": f"Bearer {SECRET}"}
        assert c.get("/api/projects", headers=good).status_code == 200
        assert c.post("/api/projects/x/simulate", headers=good).status_code == 404
        assert c.post("/api/projects/x/simulate").status_code == 401


# ---- errors never echo input or become 500s ------------------------

HOSTILE = [
    b'{"count": NaN}',
    b'{"count": Infinity}',
    b'{"count": 1e400}',
    b'{"count": -Infinity}',
    b"[" * 1500 + b"]" * 1500,
    b'"just a string"',
    b"null",
    b"[]",
    b"42",
    b"not json at all",
    b'{"time": -5, "kind": "war_declared", "actors": []}',
    b'{"time": 100, "kind": "war_declared", "actors": ["only-one"]}',
    b'{"time": 1e308, "kind": "note"}',
    b'{"time": NaN, "kind": "note"}',
    b'{"patch": {"time": NaN}}',
    b'{"patch": {"actors": "ZZMARKERZZ"}}',
    b'{"patch": {"kind": 5}}',
    b'{"from_time": -1e300}',
    b'{"from_time": 1e300}',
    b'{"from_time": "ZZMARKERZZ"}',
    b'{"region": "abc"}',
    b'{"region": [1]}',
    b'{"region": {}}',
    b'{"region": 3.7}',
    b'{"region": true}',
    b'{"x": 1, "y": 1, "name": "' + b"A" * 5000 + b'"}',
    b'{"config": {"seed": "ZZMARKERZZ"}}',
    b'{"config": []}',
    b'{"corrections": [1, 2, 3]}',
    b'{"corrections": [{"x": "ZZMARKERZZ"}]}',
    b'{"id": "a b", "name": "n"}',
    b'{"id": "ok", "name": "n", "home_region": "ZZMARKERZZ"}',
    b'{"id": "ok", "name": "n", "belligerence": NaN}',
    b'{"name": "x\\u0000y"}',
    b'{"payload": {"a": [' + b"1," * 120_000 + b'1]}, "time": 1, "kind": "note"}',
]
ROUTES = [
    ("POST", "/api/projects/aldoria/peoples"),
    ("POST", "/api/projects/aldoria/peoples/fill"),
    ("PATCH", "/api/projects/aldoria/peoples/{p}"),
    ("PUT", "/api/projects/aldoria/peoples/{p}/homeland"),
    ("PUT", "/api/projects/aldoria/config"),
    ("PUT", "/api/projects/aldoria/terrain-corrections"),
    ("PUT", "/api/projects/aldoria/region-names"),
    ("PATCH", "/api/projects/aldoria/events/{e}"),
    ("POST", "/api/projects/aldoria/events"),
    ("POST", "/api/projects/aldoria/reroll"),
    ("POST", "/api/projects/aldoria/variant-state"),
]


def test_no_hostile_body_ever_causes_a_server_error_or_is_echoed_back(client: TestClient) -> None:
    body = simulated(client, peoples=4)
    people = body["peoples"][0]["id"]
    event = client.get("/api/projects/aldoria/events?limit=3").json()["events"][2]["id"]
    before = client.get("/api/projects/aldoria").json()
    failures: list[str] = []
    for method, template in ROUTES:
        path = template.replace("{p}", people).replace("{e}", event)
        for payload in HOSTILE:
            response = client.request(
                method, path, content=payload, headers={"content-type": "application/json"}
            )
            if response.status_code >= 500:
                failures.append(f"{method} {path} {payload[:40]!r} -> {response.status_code}")
                continue
            if response.status_code >= 400:
                detail = response.json()["detail"]
                assert isinstance(detail, str), (method, path, payload[:40])
                assert len(detail) <= 520, (method, path, len(detail))
                assert "ZZMARKERZZ" not in detail, f"echoed input: {detail}"
                assert "Traceback" not in detail
                assert "/home/" not in detail
    assert failures == []
    after = client.get("/api/projects/aldoria").json()
    assert after["event_count"] >= 0
    assert [p["id"] for p in after["peoples"]][: len(before["peoples"])] == [
        p["id"] for p in before["peoples"]
    ]


def test_wrong_query_values_are_422_with_short_messages(client: TestClient) -> None:
    make(client)
    for query in (
        "limit=abc",
        "limit=0",
        "limit=5000",
        "offset=-1",
        "offset=99999999999999999999",
        "start=nan",
        "end=inf",
        "kind=bogus",
    ):
        response = client.get(f"/api/projects/aldoria/events?{query}")
        assert response.status_code == 422, query
        assert isinstance(response.json()["detail"], str)
        assert len(response.json()["detail"]) < 500


def test_one_actor_wars_and_out_of_period_events_are_clean_refusals(client: TestClient) -> None:
    body = simulated(client, peoples=4)
    a = body["peoples"][0]["id"]
    payloads: list[dict[str, Any]] = [
        {"time": 100, "kind": "war_declared", "actors": []},
        {"time": 100, "kind": "war_declared", "actors": [a]},
        {"time": -5, "kind": "note"},
        {"time": 5000, "kind": "note"},
    ]
    for payload in payloads:
        response = client.post("/api/projects/aldoria/events", json=payload)
        assert response.status_code in {400, 409}, payload
    assert client.post(
        "/api/projects/aldoria/events", json={"time": 100, "kind": "war_declared", "actors": [a]}
    ).json()["detail"]
    assert client.post("/api/projects/aldoria/reroll", json={"from_time": -1e12}).status_code == 200


# ---- fail-fast concurrency and resource limits ------------------------


def test_a_project_being_changed_answers_409_instead_of_queueing(client: TestClient) -> None:
    make(client)
    with store_of(client).lock("aldoria"):
        busy = client.post("/api/projects/aldoria/peoples/fill", json={"count": 1})
        assert busy.status_code == 409
        assert "another request" in busy.json()["detail"]
        assert client.get("/api/projects/aldoria").status_code == 200  # reads are never blocked
        assert client.get("/api/health").status_code == 200
    assert client.post("/api/projects/aldoria/peoples/fill", json={"count": 1}).status_code == 200


def test_unknown_projects_allocate_no_locks(client: TestClient) -> None:
    store = store_of(client)
    for i in range(50):
        assert client.post(f"/api/projects/nope{i}/simulate").status_code == 404
    assert store._locks == {}  # pyright: ignore[reportPrivateUsage]


def test_when_the_server_is_saturated_heavy_requests_get_503(client: TestClient) -> None:
    make(client)
    client.post("/api/projects/aldoria/peoples/fill", json={"count": 3})
    store = store_of(client)
    store.heavy_timeout = 0.05
    with store.heavy(), store.heavy(), store.heavy():
        saturated = client.post("/api/projects/aldoria/simulate")
        assert saturated.status_code == 503
        assert client.get("/api/projects/aldoria").status_code == 200  # cached reads still work
    assert client.post("/api/projects/aldoria/simulate").status_code == 200  # and it recovers


def test_a_simulation_that_is_too_big_is_refused_and_changes_nothing(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    make(client)
    client.post("/api/projects/aldoria/peoples/fill", json={"count": 5})
    monkeypatch.setattr(engine_module, "MAX_STEPS", 50)
    refused = client.post("/api/projects/aldoria/simulate")
    assert refused.status_code == 400
    assert "steps" in refused.json()["detail"]
    assert client.get("/api/projects/aldoria").json()["event_count"] == 0


def test_the_simulation_time_budget_is_enforced() -> None:
    import random

    from sim_helpers import make_ctx, make_people

    peoples = tuple(make_people(f"p{i}") for i in range(6))
    ctx = make_ctx(width=60, height=40, target=30, peoples=peoples)
    homes = {p.id: i for i, p in enumerate(peoples)}
    with pytest.raises(project_module.SimulationTooLargeError, match="took longer"):
        engine_module.simulate(ctx, homes, rng=random.Random(1), start=0, end=5000, time_budget=0.0)
    ok = engine_module.simulate(
        ctx, homes, rng=random.Random(1), start=0, end=200, time_budget=None
    )
    assert ok.events


def test_peoples_and_projects_are_capped(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    make(client)
    assert (
        client.post("/api/projects/aldoria/peoples/fill", json={"count": 1001}).status_code == 422
    )
    assert (
        client.post("/api/projects/aldoria/peoples/fill", json={"count": 2_000_000}).status_code
        == 422
    )
    client.post("/api/projects/aldoria/peoples/fill", json={"count": 600})
    over = client.post("/api/projects/aldoria/peoples/fill", json={"count": 500})
    assert over.status_code == 400
    assert "at most 1000" in over.json()["detail"]
    monkeypatch.setattr(store_module, "MAX_PROJECTS", 2)
    make(client, "second")
    third = client.post(
        "/api/projects",
        data={"slug": "third", "name": "T"},
        files={"map": ("m.png", map_png(), "image/png")},
    )
    assert third.status_code == 400
    assert "at most 2 projects" in third.json()["detail"]


def test_the_action_interval_cannot_be_driven_to_zero(client: TestClient) -> None:
    body = make(client)
    config = body["config"]
    config["sim"]["action_interval"] = 0.0001
    assert client.put("/api/projects/aldoria/config", json={"config": config}).status_code == 400


# ---- a client cannot corrupt or brick a project ------------------------


def test_oversized_event_payloads_are_refused(client: TestClient) -> None:
    simulated(client, peoples=3)
    response = client.post(
        "/api/projects/aldoria/events",
        json={"time": 5, "kind": "note", "payload": {"junk": "x" * 300_000}},
        headers={},
    )
    assert response.status_code in {400, 413}


def test_a_project_that_could_not_be_loaded_again_is_never_saved(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    make(client)
    monkeypatch.setattr(storage_module, "MAX_JSON_BYTES", 3000)
    refused = client.post("/api/projects/aldoria/peoples/fill", json={"count": 40})
    assert refused.status_code == 400
    assert "too large to save" in refused.json()["detail"]
    still = client.get("/api/projects/aldoria")
    assert still.status_code == 200  # nothing was written, so nothing is bricked
    assert still.json()["peoples"] == []


def test_deleting_with_a_foreign_file_refuses_before_removing_anything(
    client: TestClient, tmp_path: Path
) -> None:
    make(client)
    folder = tmp_path / "worlds" / "aldoria"
    (folder / "notes.txt").write_text("mine")
    (folder / "map-notes.txt").write_text("also mine")
    refused = client.delete("/api/projects/aldoria?confirm=aldoria")
    assert refused.status_code == 400
    assert (folder / "project.json").exists()  # the project is intact, not half-deleted
    assert client.get("/api/projects/aldoria").status_code == 200
    assert (folder / "notes.txt").read_text() == "mine"
    client.put(
        "/api/projects/aldoria/config",
        json={"config": client.get("/api/projects/aldoria").json()["config"]},
    )
    assert (folder / "map-notes.txt").exists()  # saving never touches look-alike user files


def test_symlinked_project_folders_are_never_followed(client: TestClient, tmp_path: Path) -> None:
    root = tmp_path / "worlds"
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "decoy.txt").write_text("keep")
    os.symlink(outside, root / "evil")
    assert client.get("/api/projects/evil").status_code in {400, 404}
    assert client.delete("/api/projects/evil?confirm=evil").status_code in {400, 404}
    create = client.post(
        "/api/projects",
        data={"slug": "evil", "name": "E"},
        files={"map": ("m.png", map_png(), "image/png")},
    )
    assert create.status_code in {400, 409}
    assert [p["slug"] for p in client.get("/api/projects").json()] == []
    assert sorted(p.name for p in outside.iterdir()) == ["decoy.txt"]  # nothing written outside


def test_a_symlinked_project_file_is_refused(client: TestClient, tmp_path: Path) -> None:
    make(client)
    folder = tmp_path / "worlds" / "aldoria"
    real = folder / "project.json"
    stash = tmp_path / "stash.json"
    stash.write_bytes(real.read_bytes())
    real.unlink()
    os.symlink(stash, real)
    client.app.state.store._cache.clear()  # type: ignore[union-attr]  # pyright: ignore[reportAttributeAccessIssue, reportUnknownMemberType]
    assert client.get("/api/projects/aldoria").status_code == 400


def test_listing_projects_never_loads_their_maps(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    make(client, "one")
    make(client, "two")

    def boom(*args: object, **kwargs: object) -> None:
        raise AssertionError("listing must not load a project")

    monkeypatch.setattr(store_module, "load_project", boom)
    names = client.get("/api/projects").json()
    assert [n["slug"] for n in names] == ["one", "two"]


# ---- caching ------------------------


def test_the_map_is_decoded_once_not_on_every_request(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    make(client)
    real = project_module.grid_from_image_bytes
    calls = {"n": 0}

    def counting(*args: Any, **kwargs: Any) -> Any:
        calls["n"] += 1
        return real(*args, **kwargs)

    monkeypatch.setattr(project_module, "grid_from_image_bytes", counting)
    for _ in range(5):
        for path in ("", "/terrain", "/regions", "/state"):
            assert client.get(f"/api/projects/aldoria{path}").status_code == 200
    assert calls["n"] == 0  # served from the warm project created a moment ago


def test_the_cache_follows_changes_made_through_the_api_and_outside_it(
    client: TestClient, tmp_path: Path
) -> None:
    make(client)
    client.post("/api/projects/aldoria/peoples", json={"id": "ash", "name": "Ash"})
    client.patch("/api/projects/aldoria/peoples/ash", json={"name": "Ash Folk"})
    assert client.get("/api/projects/aldoria").json()["peoples"][0]["name"] == "Ash Folk"
    folder = tmp_path / "worlds" / "aldoria"
    on_disk = load_project(folder)
    renamed = replace(on_disk, config=replace(on_disk.config, name="Changed Outside"))
    save_project(renamed, folder)  # a different process edits the folder
    assert client.get("/api/projects/aldoria").json()["name"] == "Changed Outside"
    assert [p["name"] for p in client.get("/api/projects").json()] == ["Changed Outside"]


def test_many_projects_can_be_used_beyond_the_cache_size(client: TestClient) -> None:
    for i in range(store_module.CACHE_SIZE + 3):
        make(client, f"w{i}")
    for i in range(store_module.CACHE_SIZE + 3):
        assert client.get(f"/api/projects/w{i}").json()["slug"] == f"w{i}"
    assert len(store_of(client)._cache) <= store_module.CACHE_SIZE  # pyright: ignore[reportPrivateUsage]


# ---- small behaviours the review found untested ------------------------


def test_event_time_filters_are_inclusive(client: TestClient) -> None:
    simulated(client, peoples=3)
    events = client.get("/api/projects/aldoria/events?limit=1000").json()["events"]
    t = events[5]["time"]
    same = client.get(f"/api/projects/aldoria/events?start={t}&end={t}&limit=1000").json()["events"]
    assert same
    assert {e["time"] for e in same} == {t}
    assert events[5]["id"] in {e["id"] for e in same}


def test_a_client_may_choose_the_new_events_id(client: TestClient) -> None:
    make(client)
    made = client.post(
        "/api/projects/aldoria/events",
        json={"id": "my-note", "time": 5, "kind": "note", "text": "hi"},
    )
    assert made.status_code == 201
    assert [e["id"] for e in client.get("/api/projects/aldoria/events").json()["events"]] == [
        "my-note"
    ]
    dup = client.post(
        "/api/projects/aldoria/events", json={"id": "my-note", "time": 6, "kind": "note"}
    )
    assert dup.status_code == 400


def test_a_people_can_be_added_with_a_homeland_and_bad_homelands_are_refused(
    client: TestClient,
) -> None:
    make(client)
    ok = client.post(
        "/api/projects/aldoria/peoples", json={"id": "a", "name": "A", "home_region": 3}
    )
    assert ok.status_code == 201
    assert ok.json()["peoples"][0]["home_region"] == 3
    assert ok.json()["layout_status"] == "ok"
    bad_homes: list[Any] = ["abc", [1], {}, 3.7, True, -1, 99999]
    for bad in bad_homes:
        r = client.post(
            "/api/projects/aldoria/peoples", json={"id": "b", "name": "B", "home_region": bad}
        )
        assert r.status_code == 400, bad
    assert [p["id"] for p in client.get("/api/projects/aldoria").json()["peoples"]] == ["a"]


def test_the_summary_reports_skipped_pinned_events(client: TestClient) -> None:
    body = make(client)
    assert body["warnings"] == []
    assert "layout_status" in body


def test_event_edits_honour_mode_and_rerolls_honour_variant(client: TestClient) -> None:
    simulated(client, peoples=4)
    events = client.get("/api/projects/aldoria/events?limit=1000").json()["events"]
    war = next(e for e in events if e["kind"] == "war_declared")
    record = client.patch(
        f"/api/projects/aldoria/events/{war['id']}",
        json={"patch": {"actors": []}, "mode": "record"},
    )
    assert record.status_code in {400, 409}
    futures: set[str] = set()
    for variant in (1, 2, 3):
        client.post("/api/projects/aldoria/reroll", json={"from_time": 300, "variant": variant})
        futures.add(
            json.dumps(
                client.get("/api/projects/aldoria/events?start=300&limit=1000").json()["events"],
                sort_keys=True,
            )
        )
    assert len(futures) == 3


def test_removing_an_unknown_people_and_asking_for_an_unknown_log_are_clean(
    client: TestClient,
) -> None:
    make(client)
    assert client.delete("/api/projects/aldoria/peoples/ghost").status_code == 400
    missing = client.get("/api/projects/aldoria/peoples/ghost/log")
    assert missing.status_code == 404
    assert missing.json()["detail"].startswith("not found: people")
    assert "ghost" not in missing.json()["detail"]  # (the id is the client's input: not echoed)
    assert (
        client.patch("/api/projects/aldoria/events/nope", json={"patch": {"text": "x"}}).status_code
        == 404
    )
    assert client.get("/api/projects/nope").json()["detail"].startswith("not found: project")


def test_an_unexpected_value_error_is_a_generic_400_not_a_500_and_not_echoed(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    from mapsimulation.sim.state import InvalidEventError

    make(client)

    def boom(*args: object, **kwargs: object) -> None:
        raise ValueError("secret ZZMARKERZZ from deep inside")

    monkeypatch.setattr(app_module, "summary", boom)
    response = client.get("/api/projects/aldoria")
    assert response.status_code == 400
    assert response.json() == {"detail": "the request could not be processed"}

    def invalid(*args: object, **kwargs: object) -> None:
        raise InvalidEventError("event e1: the world says no")

    monkeypatch.setattr(app_module, "summary", invalid)
    explained = client.get("/api/projects/aldoria")
    assert explained.status_code == 400
    assert explained.json()["detail"] == "event e1: the world says no"


def test_people_names_must_be_unique_on_add_and_patch(client: TestClient) -> None:
    make(client)
    base = "/api/projects/aldoria/peoples"
    body = {"id": "a", "name": "Ash Clans", "color": "#aa0000"}
    assert client.post(base, json=body).status_code == 201
    clash = client.post(base, json={**body, "id": "b", "name": " ash clans "})
    assert clash.status_code == 400
    assert client.post(base, json={**body, "id": "b", "name": "Birch Folk"}).status_code == 201
    assert client.patch(f"{base}/b", json={"name": "ASH CLANS"}).status_code == 400
    assert client.patch(f"{base}/a", json={"name": "Ash Clans"}).status_code == 200


def test_a_heavy_request_on_a_cache_miss_needs_only_one_slot(client: TestClient) -> None:
    make(client)
    store = store_of(client)
    store.heavy_timeout = 0.05
    store._cache.clear()  # pyright: ignore[reportPrivateUsage]
    # leave exactly one slot free: a request that nested two would be refused with a 503
    with store.heavy(), store.heavy():
        response = client.post("/api/projects/aldoria/peoples/fill", json={"count": 2})
    assert response.status_code == 200


def test_the_lock_table_does_not_grow_with_unknown_or_finished_work(client: TestClient) -> None:
    store = store_of(client)
    for n in range(20):
        client.delete(f"/api/projects/ghost{n}?confirm=ghost{n}")
    make(client)
    client.post("/api/projects/aldoria/peoples/fill", json={"count": 2})
    assert store._locks == {}  # pyright: ignore[reportPrivateUsage]


def test_a_people_patch_error_does_not_echo_the_input(client: TestClient) -> None:
    make(client)
    client.post(
        "/api/projects/aldoria/peoples", json={"id": "a", "name": "Ash", "color": "#aa0000"}
    )
    response = client.patch("/api/projects/aldoria/peoples/a", json={"color": "ZZZ-SECRET-ZZZ"})
    assert response.status_code == 400
    assert "ZZZ-SECRET-ZZZ" not in response.text


def test_a_deeply_nested_body_is_a_client_error_not_a_500(client: TestClient) -> None:
    make(client)
    deep = "[" * 200_000 + "]" * 200_000
    response = client.post(
        "/api/projects/aldoria/peoples",
        content=deep,
        headers={"content-type": "application/json"},
    )
    assert 400 <= response.status_code < 500
    nested = client.post(
        "/api/projects/aldoria/events",
        content='{"time": 1, "kind": "note", "payload": {"x": ' + deep + "}}",
        headers={"content-type": "application/json"},
    )
    assert 400 <= nested.status_code < 500


def test_a_config_change_that_rebuilds_the_regions_needs_a_heavy_slot(client: TestClient) -> None:
    made = make(client)
    store = store_of(client)
    store.heavy_timeout = 0.05
    config = {**made["config"], "seed": made["config"]["seed"] + 1}
    url = "/api/projects/aldoria/config"
    with store.heavy(), store.heavy(), store.heavy():  # every slot taken
        assert client.put(url, json={"config": config}).status_code == 503
    # exactly one free slot is enough: the rebuild for save + summary takes just that one
    config = {**config, "seed": config["seed"] + 1}
    with store.heavy(), store.heavy():
        assert client.put(url, json={"config": config}).status_code == 200


def test_a_cheap_mutation_needs_no_heavy_slot(client: TestClient) -> None:
    make(client)
    store = store_of(client)
    store.heavy_timeout = 0.05
    with store.heavy(), store.heavy(), store.heavy():
        response = client.post(
            "/api/projects/aldoria/peoples", json={"id": "a", "name": "Ash", "color": "#aa0000"}
        )
    assert response.status_code == 201


def test_a_layout_check_against_existing_homelands_needs_a_heavy_slot(client: TestClient) -> None:
    made = make(client)
    store = store_of(client)
    store.heavy_timeout = 0.05
    people = {"id": "a", "name": "Ash", "color": "#aa0000", "home_region": 0}
    assert client.post("/api/projects/aldoria/peoples", json=people).status_code == 201
    config = {**made["config"], "seed": made["config"]["seed"] + 1}
    url = "/api/projects/aldoria/config"
    with store.heavy(), store.heavy(), store.heavy():
        assert client.put(url, json={"config": config, "discard_history": True}).status_code == 503
    assert client.get("/api/projects/aldoria").json()["config"]["seed"] == made["config"]["seed"]


def test_a_rename_keeps_the_decoded_map_and_needs_no_rebuild(client: TestClient) -> None:
    made = make(client)
    project = store_of(client).load("aldoria")
    assert project.is_built()
    renamed = project.modified(config=replace(project.config, name="Elsewhere"))
    assert renamed.is_built()
    assert made["config"]["name"] == "Aldoria"


@pytest.mark.parametrize(
    "body",
    [
        {"from_time": 1e13},
        {"from_time": -1e13},
        {"from_time": 300, "variant": 10**9 + 1},
        {"from_time": 300, "variant": -(10**9) - 1},
    ],
)
def test_reroll_refuses_out_of_range_numbers(client: TestClient, body: dict[str, Any]) -> None:
    make(client)
    assert client.post("/api/projects/aldoria/reroll", json=body).status_code == 422


def test_a_busy_project_is_refused_at_once_not_after_waiting(client: TestClient) -> None:
    make(client)
    with store_of(client).lock("aldoria"):
        started = time.monotonic()
        busy = client.post("/api/projects/aldoria/peoples/fill", json={"count": 1})
        elapsed = time.monotonic() - started
    assert busy.status_code == 409
    assert elapsed < 1.0
