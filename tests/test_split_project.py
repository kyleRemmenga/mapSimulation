"""Peoples born in the history: projects, logs, export, editing and the API."""

import functools
from collections.abc import Iterator
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from mapsimulation.api.app import create_app
from mapsimulation.edit import (
    EditConflictError,
    delete_event,
    edit_born_people,
    edit_event,
    insert_event,
    new_event_id,
    reroll,
)
from mapsimulation.history import export_markdown, people_log, touches_region
from mapsimulation.model import (
    Event,
    EventKind,
    ProjectConfig,
    SimParams,
    children_of,
    derived_peoples,
)
from mapsimulation.project import Project, ProjectError
from mapsimulation.sim.run import fill_peoples, simulate_project
from mapsimulation.sim.state import SimContext, replay
from sim_helpers import make_event_with
from test_api import make
from test_sim_setup_run import project

K = EventKind
SPLITTING = SimParams(
    alliance_chance=0.0,
    trade_chance=0.0,
    war_chance=0.0,
    betrayal_chance=0.0,
    disaster_rate=0.0,
    split_chance=0.6,
    cohesion_share=0.08,
)


@functools.cache
def splitting() -> Project:
    """Three peoples on a map where only one thing happens: realms outgrow themselves and split."""
    config = ProjectConfig(
        name="split", seed=5, target_cells_per_region=40, sim=SPLITTING, end_year=800.0
    )
    p = simulate_project(fill_peoples(project(config=config), 3))
    assert any(e.kind in (K.SPLIT, K.COLLAPSE) for e in p.events), "fixture must contain a split"
    return p


def first_split(p: Project) -> Event:
    return next(e for e in p.ordered_events() if e.kind in (K.SPLIT, K.COLLAPSE))


# ---- the project knows its born peoples -------------------------------------------------------


def test_a_project_with_splits_validates_and_lists_everyone() -> None:
    p = splitting()
    born = derived_peoples(p.events)
    assert born
    assert p.all_peoples() == (*p.peoples, *born)
    assert not {b.id for b in born} & {x.id for x in p.peoples}
    assert all(b.origin == "split" for b in born)
    # every actor in the history is a known people, so the project built at all
    assert {a for e in p.events for a in e.actors} <= {x.id for x in p.all_peoples()}


def test_an_actor_nobody_knows_is_still_rejected() -> None:
    p = splitting()
    stray = replace(p.events[0], id="zz", actors=("nobody",))
    with pytest.raises(ProjectError, match="unknown peoples"):
        p.evolve(events=(*p.events, stray))


def test_a_born_people_cannot_reuse_a_dms_people_id() -> None:
    p = splitting()
    event = first_split(p)
    child = derived_peoples([event])[0]
    clash = replace(p.peoples[0], id=child.id)
    with pytest.raises(ProjectError, match="reuses an existing id"):
        p.evolve(peoples=(clash, *p.peoples[1:]))


def test_removing_a_parent_whose_children_exist_is_refused() -> None:
    p = splitting()
    parent = first_split(p).actors[0]
    with pytest.raises(ProjectError, match="unknown peoples"):
        p.evolve(peoples=tuple(x for x in p.peoples if x.id != parent))


# ---- logs, regions, export --------------------------------------------------------------------


def test_a_split_appears_in_the_parents_and_the_childs_logs() -> None:
    p = splitting()
    event = first_split(p)
    for pid in event.actors:
        assert event in people_log(p.events, pid)


def test_a_split_touches_the_regions_that_broke_away() -> None:
    p = splitting()
    event = first_split(p)
    listed: list[int] = []
    if event.kind == K.SPLIT:
        regions = event.payload["regions"]
        assert isinstance(regions, list)
        listed = [r for r in regions if isinstance(r, int)]
    else:
        children = event.payload["children"]
        assert isinstance(children, list)
        for entry in children:
            assert isinstance(entry, dict)
            regions = entry["regions"]
            assert isinstance(regions, list)
            listed += [r for r in regions if isinstance(r, int)]
    assert listed
    for region in listed[:3]:
        assert touches_region(event, region)
    assert not touches_region(event, 10**6)


def test_export_gives_every_born_people_a_section_with_names_resolved() -> None:
    p = splitting()
    text = export_markdown(p)
    for born in derived_peoples(p.events):
        assert f"## {born.name}" in text
    assert "{people:" not in text
    assert "{region:" not in text


def test_export_survives_a_changed_layout_with_plain_region_numbers() -> None:
    p = splitting()
    moved = replace(p, config=replace(p.config, seed=p.config.seed + 1))
    assert moved.layout_status() == "changed"
    text = export_markdown(moved)
    assert "## Chronicle" in text
    assert "{region:" not in text  # (placeholders become "region N", never wrong names)
    for born in derived_peoples(moved.events):
        assert f"## {born.name}" in text


def test_region_references_in_a_collapse_are_checked() -> None:
    p = splitting()
    collapse = next((e for e in p.events if e.kind == K.COLLAPSE), None)
    if collapse is None:
        cfg = replace(
            p.config,
            sim=replace(SPLITTING, collapse_share=0.1, cohesion_share=0.05),
            end_year=2000.0,
        )
        q = simulate_project(fill_peoples(project(config=cfg), 3))
        collapse = next((e for e in q.events if e.kind == K.COLLAPSE), None)
        p = q
    if collapse is None:
        pytest.skip("this map never collapsed")
    children = collapse.payload["children"]
    assert isinstance(children, list)
    bad = replace(
        collapse,
        payload={"children": [{**children[0], "regions": [10**6]}, *children[1:]]},  # type: ignore[dict-item]
    )
    broken = replace(p, events=tuple(bad if e.id == collapse.id else e for e in p.events))
    with pytest.raises(ProjectError, match="region"):
        broken.validate_references()


# ---- editing ----------------------------------------------------------------------------------


def test_deleting_a_split_that_later_events_depend_on_is_refused_in_record_mode() -> None:
    p = splitting()
    event = first_split(p)
    child = event.actors[1]
    later = [e for e in p.events if e.time > event.time and child in e.actors]
    assert later, "the new people must have done something after splitting"
    with pytest.raises(EditConflictError):
        delete_event(p, event.id, mode="record")


def test_deleting_a_split_by_resimulating_leaves_a_consistent_history() -> None:
    p = splitting()
    event = first_split(p)
    result = delete_event(p, event.id, mode="resimulate")
    q = result.project
    assert event.id not in {e.id for e in q.events} or any(
        e.id == event.id and e.kind != event.kind for e in q.events
    )
    # whatever happened instead, the history replays and every actor is known
    assert {a for e in q.events for a in e.actors} <= {x.id for x in q.all_peoples()}
    q.validate_references()


def test_a_pinned_split_survives_a_reroll_and_keeps_its_child() -> None:
    p = splitting()
    event = first_split(p)
    pinned = edit_event(p, event.id, {"text": "The old kingdom cracked."}, mode="record").project
    # (a variant in which the split can still happen: in others the new future leaves the parent
    # without that region, and the pinned split becomes a warning instead, as tested elsewhere)
    redone = reroll(pinned, 0.0, variant=1).project
    kept = next(e for e in redone.events if e.id == event.id)
    assert kept.pinned
    assert kept.kind == event.kind
    assert set(kept.actors) <= {x.id for x in redone.all_peoples()}
    assert {c.id for c in derived_peoples([event])} <= {
        c.id for c in derived_peoples(redone.events)
    }


def test_a_dm_can_insert_a_secession_and_it_is_kept_as_a_pinned_fact() -> None:
    p = splitting()
    parent = p.peoples[0].id
    ordered = p.ordered_events()
    # a moment when the parent holds several regions: after its third expansion
    expansions = [e for e in ordered if e.kind == K.EXPANSION and e.actors == (parent,)]
    moment = expansions[2].time
    past = [e for e in ordered if e.time <= moment]
    state = replay(
        SimContext(p.region_map(), {x.id: x for x in p.peoples}, p.config.sim), past, 0.0
    )
    owned = sorted(state.regions_of[parent])
    assert len(owned) >= 3
    child = {"id": "newfolk", "name": "Newfolk", "origin": "split", "color": "#123456"}
    event = replace(
        make_event_with(
            K.SPLIT,
            (parent, "newfolk"),
            moment + 0.001,
            {
                "child": child,
                "cause": "secession",
                "regions": owned[-1:],
                "population_share": 0.1,
            },
        ),
        id=new_event_id(p),
    )

    q = insert_event(p, event, mode="resimulate").project

    assert "newfolk" in {x.id for x in q.all_peoples()}
    kept = next(e for e in q.events if e.id == event.id)
    assert kept.pinned
    assert kept.source == "dm"
    assert q.validate_references() is None
    end = replay(
        SimContext(q.region_map(), {x.id: x for x in q.peoples}, q.config.sim),
        q.ordered_events(),
        q.config.start_year,
    )
    later = [e for e in q.events if "newfolk" in e.actors and e.id != event.id]
    assert end.is_alive("newfolk") or later  # it lived on, or its end is on record


def test_a_pinned_event_about_a_vanished_child_becomes_a_warning_not_a_crash() -> None:
    p = splitting()
    event = first_split(p)
    child = event.actors[1]
    act = next(e for e in p.ordered_events() if e.time > event.time and child in e.actors)
    pinned = edit_event(p, act.id, {"text": "A deed of the rebels."}, mode="record").project
    q = delete_event(pinned, event.id, mode="resimulate")
    warned = [w for w in q.warnings if w.event_id == act.id]
    assert warned or act.id not in {e.id for e in q.project.events}
    assert {a for e in q.project.events for a in e.actors} <= {
        x.id for x in q.project.all_peoples()
    }


# ---- the API ----------------------------------------------------------------------------------


@pytest.fixture
def client(tmp_path: Path) -> Iterator[TestClient]:
    with TestClient(create_app(tmp_path / "worlds")) as c:
        yield c


def splitting_world(client: TestClient) -> dict[str, Any]:
    make(client)
    config = client.get("/api/projects/aldoria").json()["config"]
    config["sim"].update(
        {"split_chance": 0.6, "cohesion_share": 0.08, "disaster_rate": 0.0, "war_chance": 0.0}
    )
    config["end_year"] = 800.0
    assert client.put("/api/projects/aldoria/config", json={"config": config}).status_code == 200
    assert client.post("/api/projects/aldoria/peoples/fill", json={"count": 3}).status_code == 200
    assert client.post("/api/projects/aldoria/simulate").status_code == 200
    body: dict[str, Any] = client.get("/api/projects/aldoria").json()
    return body


def test_the_summary_lists_born_peoples_with_parent_and_year(client: TestClient) -> None:
    body = splitting_world(client)
    born = body["derived_peoples"]
    assert born
    for person in born:
        assert person["origin"] == "split"
        assert person["parent"] in {p["id"] for p in body["peoples"]} | {b["id"] for b in born}
        assert 0 <= person["born"] <= 800
        assert person["temperament"]
    assert not {b["id"] for b in born} & {p["id"] for p in body["peoples"]}


def test_a_born_peoples_log_and_state_are_served(client: TestClient) -> None:
    body = splitting_world(client)
    child = body["derived_peoples"][0]["id"]
    log = client.get(f"/api/projects/aldoria/peoples/{child}/log")
    assert log.status_code == 200
    assert log.json()["events"]
    assert client.get("/api/projects/aldoria/peoples/ghost/log").status_code == 404
    state = client.get("/api/projects/aldoria/state").json()
    assert child in state["peoples"]
    export = client.get("/api/projects/aldoria/export.md").text
    assert body["derived_peoples"][0]["name"] in export


def test_born_peoples_cannot_be_deleted_or_duplicated_like_the_dms(client: TestClient) -> None:
    body = splitting_world(client)
    child = body["derived_peoples"][0]
    assert client.delete(f"/api/projects/aldoria/peoples/{child['id']}").status_code in (400, 404)
    clash = client.post(
        "/api/projects/aldoria/peoples", json={"id": "fresh", "name": child["name"].upper()}
    )
    assert clash.status_code == 400  # a name a born people already has is taken


def test_events_of_kind_split_and_collapse_can_be_filtered(client: TestClient) -> None:
    splitting_world(client)
    events = client.get("/api/projects/aldoria/events?kind=split&kind=collapse&limit=500").json()
    assert events["events"]
    assert {e["kind"] for e in events["events"]} <= {"split", "collapse"}


def test_a_client_cannot_pass_itself_off_as_a_born_people(client: TestClient) -> None:
    make(client)
    added = client.post(
        "/api/projects/aldoria/peoples", json={"id": "sly", "name": "Sly", "origin": "split"}
    )
    assert added.status_code == 201
    assert added.json()["peoples"][0]["origin"] == "dm"


def test_born_peoples_are_computed_once_per_project() -> None:
    p = splitting()
    assert p.born_peoples() is p.born_peoples()
    assert [c.id for c, _, _ in p.born_peoples().values()] == [
        c.id for c in derived_peoples(p.events)
    ]


def test_filling_in_random_peoples_after_a_simulation_never_clashes_with_born_peoples() -> None:
    p = splitting()
    born = {x.id for x in p.all_peoples()}
    filled = fill_peoples(p, 20)
    ids = [x.id for x in filled.all_peoples()]
    assert len(ids) == len(set(ids)) == len(born) + 20
    names = [x.name.casefold() for x in filled.all_peoples()]
    assert len(names) == len(set(names))


# ---- editing a born people ---------------------------------------------------------------------


def test_a_born_peoples_traits_and_name_can_be_edited_in_place() -> None:
    p = splitting()
    child = derived_peoples(p.events)[0]
    updated = replace(child, name="The Renamed", belligerence=0.99, color="#123456")
    result = edit_born_people(p, updated)
    q = result.project
    assert result.warnings == ()
    edited = next(x for x in derived_peoples(q.events) if x.id == child.id)
    assert edited == updated
    assert len(q.events) == len(p.events)  # a record edit: nothing regenerated
    assert [e.id for e in q.events] == [e.id for e in p.events]
    birth = next(e for e in q.events if child.id in (c.id for c in children_of(e)))
    assert birth.pinned
    assert birth.source == "dm"
    others = [x for x in derived_peoples(q.events) if x.id != child.id]
    assert others == [x for x in derived_peoples(p.events) if x.id != child.id]


def test_editing_a_born_people_survives_a_resimulation() -> None:
    p = splitting()
    child = derived_peoples(p.events)[0]
    q = edit_born_people(p, replace(child, name="The Renamed")).project
    birth = next(e for e in q.events if e.pinned and e.kind in (K.SPLIT, K.COLLAPSE))
    # (re-roll from just before the birth, so the pinned split is still possible and so is applied
    # as a fixed fact: a re-roll from year 0 may make it impossible, which warns instead)
    again = reroll(q, birth.time - 0.5).project
    assert "The Renamed" in {x.name for x in derived_peoples(again.events)}


def test_editing_a_born_people_that_does_not_exist_is_refused() -> None:
    p = splitting()
    ghost = replace(derived_peoples(p.events)[0], id="ghost")
    with pytest.raises(ProjectError, match="unknown people"):
        edit_born_people(p, ghost)


def test_a_collapse_successor_can_be_edited_too() -> None:
    p = splitting()
    config = replace(p.config, sim=replace(SPLITTING, collapse_share=0.1, split_chance=1.0))
    p = simulate_project(fill_peoples(project(config=config), 3))
    collapse = next((e for e in p.events if e.kind == K.COLLAPSE), None)
    assert collapse is not None, "fixture must contain a collapse"
    target = children_of(collapse)[-1]
    q = edit_born_people(p, replace(target, martial=0.01)).project
    after = {x.id: x for x in derived_peoples(q.events)}
    assert after[target.id].martial == 0.01
    assert all(after[c.id] == c for c in children_of(collapse)[:-1])


def test_the_api_edits_a_born_people(client: TestClient) -> None:
    body = splitting_world(client)
    child = body["derived_peoples"][0]
    patched = client.patch(
        f"/api/projects/aldoria/peoples/{child['id']}",
        json={"name": "Renamed Folk", "belligerence": 0.9},
    )
    assert patched.status_code == 200
    after = next(b for b in patched.json()["derived_peoples"] if b["id"] == child["id"])
    assert after["name"] == "Renamed Folk"
    assert after["belligerence"] == 0.9
    assert after["parent"] == child["parent"]
    assert after["born"] == child["born"]
    assert patched.json()["event_count"] == body["event_count"]


def test_the_api_refuses_a_born_people_edit_that_clashes_or_is_invalid(client: TestClient) -> None:
    body = splitting_world(client)
    child = body["derived_peoples"][0]["id"]
    url = f"/api/projects/aldoria/peoples/{child}"
    taken = body["peoples"][0]["name"]
    assert client.patch(url, json={"name": taken}).status_code == 400
    others = [b for b in body["derived_peoples"] if b["id"] != child]
    if others:  # (another born people's name is taken too, whatever the case)
        assert client.patch(url, json={"name": others[0]["name"].upper()}).status_code == 400
    assert client.patch(url, json={"belligerence": 7}).status_code == 400
    assert client.patch(url, json={"origin": "dm"}).status_code == 400
    assert (
        client.patch("/api/projects/aldoria/peoples/ghost", json={"name": "x"}).status_code == 400
    )


def test_the_dms_hand_works_after_a_people_was_born() -> None:
    """`world_at` must not register born peoples twice (once as known, once from their event)."""
    from mapsimulation.hand import order_event, world_at

    p = splitting()
    born = next(e for e in p.ordered_events() if e.kind in (K.SPLIT, K.COLLAPSE))
    after = born.time + 1.0
    _, state = world_at(p, after)
    assert set(state.extra_peoples) == {c.id for c in children_of(born)}
    event = order_event(p, new_event_id(p), "disaster", after, region=0, disaster="plague")
    assert event.kind is K.DISASTER
