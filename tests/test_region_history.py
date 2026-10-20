"""Everything that happened in one region: which events count, and the API filter."""

from collections.abc import Iterator
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from mapsimulation.api.app import create_app
from mapsimulation.history import touches_region
from mapsimulation.model import EventKind
from mapsimulation.storage import load_project, save_project
from sim_helpers import make_event
from test_api import make, simulated

K = EventKind


@pytest.fixture
def client(tmp_path: Path) -> Iterator[TestClient]:
    with TestClient(create_app(tmp_path / "worlds")) as c:
        yield c


@pytest.mark.parametrize(
    ("event", "region", "expected"),
    [
        (make_event(K.FOUNDING, ("a",), region=4, population=500), 4, True),
        (
            make_event(K.PLACE, ("a",), region=4, action="found"),
            4,
            True,
        ),  # a place is in its region
        (make_event(K.PLACE, ("a",), region=4, action="found"), 5, False),
        (make_event(K.FOUNDING, ("a",), region=4, population=500), 5, False),
        (make_event(K.EXPANSION, ("a",), region=7, by_sea=True, from_region=2), 2, True),
        (make_event(K.EXPANSION, ("a",), region=7, by_sea=True, from_region=2), 7, True),
        (make_event(K.DISASTER, (), region=1, regions=[1, 3, 8], ruins={"8": 90.0}), 3, True),
        (make_event(K.DISASTER, (), region=1, regions=[1, 3, 8], ruins={"8": 90.0}), 8, True),
        (make_event(K.DISASTER, (), region=1, regions=[1, 3, 8], ruins={"8": 90.0}), 9, False),
        (make_event(K.DISASTER, ("a",), region=1, lost_regions=[6]), 6, True),
        (make_event(K.WAR_ENDED, ("a", "b"), regions_taken=[5, 6]), 6, True),
        (make_event(K.WAR_ENDED, ("a", "b"), regions_taken=[5, 6]), 4, False),
        (make_event(K.WAR_DECLARED, ("a", "b")), 0, False),
        (make_event(K.ALLIANCE, ("a", "b")), 0, False),
    ],
)
def test_which_events_concern_a_region(event: Any, region: int, expected: bool) -> None:
    assert touches_region(event, region) is expected


def test_a_note_that_mentions_a_region_belongs_to_it_but_not_to_lookalike_numbers() -> None:
    note = replace(make_event(K.NOTE), text="Ash fell on {region:12} for a year.")
    assert touches_region(note, 12)
    assert not touches_region(note, 1)
    assert not touches_region(note, 2)
    assert not touches_region(note, 122)


def test_unrelated_payload_values_are_not_mistaken_for_regions() -> None:
    odd = make_event(K.NOTE, regions="all", lost_regions={"3": 1}, ruins=[3], from_region="3")
    assert not touches_region(odd, 3)


# ---- the API filter ---------------------------------------------------------------------


def events_of(client: TestClient, query: str) -> list[dict[str, Any]]:
    response = client.get(f"/api/projects/aldoria/events?limit=1000&{query}")
    assert response.status_code == 200, response.text
    found: list[dict[str, Any]] = response.json()["events"]
    return found


def test_the_region_filter_returns_that_regions_story_in_order(client: TestClient) -> None:
    simulated(client, peoples=6)
    everything = events_of(client, "")
    placed = {e["region"] for e in everything if e["region"] is not None}
    assert placed
    for region in sorted(placed)[:8]:
        story = events_of(client, f"region={region}")
        assert [e["time"] for e in story] == sorted(e["time"] for e in story)
        assert {e["id"] for e in everything if e["region"] == region} <= {e["id"] for e in story}
    # events that name regions only in their payload are found through those regions too
    named = [
        (e, r)
        for e in everything
        for key in ("regions", "lost_regions", "regions_taken")
        for r in e["payload"].get(key, [])[:1]
    ]
    assert named
    for event, region in named[:15]:
        assert event["id"] in {e["id"] for e in events_of(client, f"region={region}")}


def test_the_region_filter_combines_with_the_other_filters_and_paging(client: TestClient) -> None:
    simulated(client, peoples=6)
    founding = next(e for e in events_of(client, "kind=founding"))
    region = founding["region"]
    both = events_of(client, f"region={region}&kind=founding")
    assert [e["id"] for e in both] == [
        e["id"] for e in events_of(client, f"region={region}") if e["kind"] == "founding"
    ]
    owner = founding["actors"][0]
    assert all(owner in e["actors"] for e in events_of(client, f"region={region}&people={owner}"))
    page = client.get(f"/api/projects/aldoria/events?region={region}&limit=1").json()
    assert page["total"] >= 1
    assert len(page["events"]) == 1


def test_a_region_nothing_happened_in_has_an_empty_story(client: TestClient) -> None:
    make(client)
    response = client.get("/api/projects/aldoria/events?region=0")
    assert response.json() == {"total": 0, "offset": 0, "events": []}


@pytest.mark.parametrize("region", ["-1", "abc", "1.5", "1000000001"])
def test_a_bad_region_number_is_a_clean_422(client: TestClient, region: str) -> None:
    make(client)
    assert client.get(f"/api/projects/aldoria/events?region={region}").status_code == 422


def test_a_region_story_is_refused_when_the_map_no_longer_matches(
    client: TestClient, tmp_path: Path
) -> None:
    simulated(client, peoples=3)
    folder = tmp_path / "worlds" / "aldoria"
    project = load_project(folder)
    changed = replace(
        project, config=replace(project.config, target_cells_per_region=33)
    )  # bypasses the guard, as a hand-edited project.json would
    save_project(changed, folder)
    assert client.get("/api/projects/aldoria/events?region=0").status_code == 400
    assert client.get("/api/projects/aldoria/events").status_code == 200  # plain log still reads


def test_the_kind_filter_takes_several_kinds_at_once(client: TestClient) -> None:
    simulated(client, peoples=6)
    wars = events_of(client, "kind=war_declared&kind=war_ended")
    assert wars
    assert {e["kind"] for e in wars} <= {"war_declared", "war_ended"}
    only_declared = events_of(client, "kind=war_declared")
    only_ended = events_of(client, "kind=war_ended")
    assert len(wars) == len(only_declared) + len(only_ended)
    assert [e["time"] for e in wars] == sorted(e["time"] for e in wars)
    assert client.get("/api/projects/aldoria/events?kind=sorcery").status_code == 422
    assert len(events_of(client, "")) > len(wars)  # no kind: everything


def test_a_peoples_history_can_be_narrowed_to_diplomacy(client: TestClient) -> None:
    body = simulated(client, peoples=8)
    seen = 0
    for people in body["peoples"]:
        pid = people["id"]
        diplomatic = events_of(client, f"people={pid}&kind=alliance&kind=treaty_broken&kind=trade")
        assert all(pid in e["actors"] for e in diplomatic)
        assert {e["kind"] for e in diplomatic} <= {"alliance", "treaty_broken", "trade"}
        seen += len(diplomatic)
    assert seen > 0


def test_event_regions_collects_every_way_an_event_names_a_region() -> None:
    from mapsimulation.history import event_regions
    from mapsimulation.model import Event, EventKind

    event = Event(
        id="e1", time=1.0, kind=EventKind.WAR_ENDED, actors=("a", "b"), region=4,
        text="Won {region:9} and lost {region:10}.",
        payload={
            "regions_taken": [1, 2, True, "x"], "lost_regions": [3], "from_region": 5,
            "children": [{"regions": [6]}, "junk", {"regions": "no"}],
            "ruins": {"7": 100.0, "bad": 1.0, "9" * 5000: 1.0, "١٢": 1.0},
        },
    )  # fmt: skip
    assert event_regions(event) == {1, 2, 3, 4, 5, 6, 7, 9, 10}
    bare = Event(id="e2", time=0.0, kind=EventKind.NOTE, actors=(), text="Nothing here.")
    assert event_regions(bare) == set()
