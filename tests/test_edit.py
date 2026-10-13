"""Editing history: record-only edits, re-simulation, pinned facts, and warnings."""

import functools
import json
from dataclasses import replace
from pathlib import Path

import pytest
from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st

from mapsimulation.edit import (
    EditConflictError,
    delete_event,
    edit_event,
    insert_event,
    new_event_id,
    reroll,
    warnings_in,
)
from mapsimulation.history import render_events
from mapsimulation.model import Event, EventKind, ProjectConfig, SimParams
from mapsimulation.project import Project, ProjectError
from mapsimulation.sim.run import fill_peoples, simulate_project
from mapsimulation.sim.state import SimContext, replay
from mapsimulation.storage import load_project, save_project
from sim_helpers import make_event
from test_sim_setup_run import project

K = EventKind
QUIET = SimParams(
    alliance_chance=0.0, trade_chance=0.0, war_chance=0.0, betrayal_chance=0.0, disaster_rate=0.0
)


@functools.cache
def busy() -> Project:
    """A full default simulation: wars, alliances, trade and disasters."""
    return simulate_project(fill_peoples(project(), 8))


@functools.cache
def quiet() -> Project:
    """Three peoples that only expand: nothing random happens beyond land settlement."""
    config = ProjectConfig(
        name="quiet", seed=5, target_cells_per_region=60, sim=QUIET, end_year=600.0
    )
    return simulate_project(fill_peoples(project(config=config), 3))


def ids(p: Project) -> list[str]:
    return [e.id for e in p.events]


def pids(p: Project) -> list[str]:
    return [x.id for x in p.peoples]


def full_replay(p: Project):
    ctx = SimContext(p.region_map(), {x.id: x for x in p.peoples}, p.config.sim)
    return replay(ctx, p.ordered_events(), p.config.start_year)


def assert_consistent(p: Project) -> None:
    """The history adds up: unique ids, chronological, replays, references resolve."""
    assert len(set(ids(p))) == len(p.events)
    assert [e.time for e in p.events] == sorted(e.time for e in p.events)
    full_replay(p)
    p.validate_references()


def dm_event(
    p: Project, kind: EventKind, actors: tuple[str, ...], time: float, **payload: object
) -> Event:
    return replace(
        make_event(kind, actors, time=time, **payload),  # type: ignore[arg-type]
        id=new_event_id(p),
    )


# ---- record mode ------------------------


def test_a_text_edit_changes_only_that_event_and_pins_it_as_the_dms() -> None:
    p = busy()
    target = p.events[5]
    result = edit_event(p, target.id, {"text": "Remembered differently."}, mode="record")
    edited = result.project.events[5]
    assert edited.id == target.id
    assert edited.text == "Remembered differently."
    assert edited.pinned
    assert edited.source == "dm"
    assert result.warnings == ()
    assert result.project.events[:5] == p.events[:5]
    assert result.project.events[6:] == p.events[6:]
    assert (edited.kind, edited.actors, edited.region, edited.payload, edited.time) == (
        target.kind,
        target.actors,
        target.region,
        target.payload,
        target.time,
    )


def test_an_edit_can_opt_out_of_pinning() -> None:
    p = busy()
    result = edit_event(p, p.events[5].id, {"text": "x", "pinned": False}, mode="record")
    assert not result.project.events[5].pinned
    assert result.project.events[5].source == "dm"


def test_bad_edits_are_rejected_cleanly() -> None:
    p = busy()
    target = p.events[5].id
    with pytest.raises(ProjectError, match="cannot edit"):
        edit_event(p, target, {"id": "other"}, mode="record")
    with pytest.raises(ProjectError, match="cannot edit"):
        edit_event(p, target, {"source": "sim"}, mode="record")
    with pytest.raises(ProjectError, match="no event with id"):
        edit_event(p, "nope", {"text": "x"}, mode="record")
    with pytest.raises(ProjectError, match="invalid edit"):
        edit_event(p, target, {"time": float("nan")}, mode="record")
    with pytest.raises(ProjectError, match="invalid edit"):
        edit_event(p, target, {"kind": "explosion"}, mode="record")
    with pytest.raises(ProjectError, match="no event with id"):
        delete_event(p, "nope")
    with pytest.raises(ProjectError, match="unknown peoples"):
        edit_event(p, target, {"actors": ("ghost",)}, mode="record")
    with pytest.raises(ProjectError, match="unknown peoples"):
        edit_event(p, target, {"actors": ("ghost",)})
    with pytest.raises(ProjectError, match="already exists"):
        insert_event(p, replace(make_event(K.NOTE), id=target), mode="record")


def test_a_record_edit_that_would_break_the_history_is_refused_with_the_reason() -> None:
    p = busy()
    founding = next(e for e in p.events if e.kind == K.FOUNDING)
    other = next(e for e in p.events if e.kind == K.FOUNDING and e.id != founding.id)
    with pytest.raises(EditConflictError, match="already owned") as info:
        edit_event(p, founding.id, {"region": other.region}, mode="record")
    assert "resimulate" in str(info.value)
    war = next(e for e in p.events if e.kind == K.WAR_DECLARED)
    with pytest.raises(EditConflictError, match="no war"):
        delete_event(p, war.id, mode="record")  # its ending would be left dangling


def test_record_mode_can_delete_and_insert_harmless_events() -> None:
    p = busy()
    note = dm_event(p, K.NOTE, (), 123.4)
    note = replace(note, text="A comet was seen.")
    with_note = insert_event(p, note, mode="record").project
    assert_consistent(with_note)
    position = ids(with_note).index(note.id)
    assert with_note.events[position - 1].time <= 123.4 <= with_note.events[position + 1].time
    assert with_note.events[position].pinned
    assert with_note.events[position].source == "dm"
    gone = delete_event(with_note, note.id, mode="record").project
    assert gone.events == p.events


def test_record_mode_time_changes_keep_chronological_order() -> None:
    p = insert_event(
        busy(), replace(dm_event(busy(), K.NOTE, (), 10.0), text="a"), mode="record"
    ).project
    note = next(e for e in p.events if e.kind == K.NOTE and e.source == "dm")
    moved = edit_event(p, note.id, {"time": 500.0}, mode="record").project
    assert_consistent(moved)
    assert next(e for e in moved.events if e.id == note.id).time == 500.0


def test_edits_are_refused_when_the_map_layout_no_longer_matches() -> None:
    p = busy()
    stale = replace(p, config=replace(p.config, target_cells_per_region=33))
    assert stale.layout_status() == "changed"
    for call in (
        lambda: edit_event(stale, p.events[5].id, {"text": "x"}, mode="record"),
        lambda: delete_event(stale, p.events[5].id),
        lambda: reroll(stale, 100.0),
    ):
        with pytest.raises(ProjectError, match="layout changed"):
            call()


# ---- resimulate: what is kept, what is regenerated ------------------------


def test_deleting_a_war_keeps_everything_before_it_and_regenerates_after() -> None:
    p = busy()
    war = next(
        e for e in p.events if e.kind == K.WAR_DECLARED and not e.payload.get("intervention")
    )
    before = [e for e in p.events if e.time < war.time]
    result = delete_event(p, war.id)
    q = result.project
    assert war.id not in ids(q)
    assert list(q.events[: len(before)]) == before  # the past is untouched, event for event
    assert_consistent(q)
    assert q.events != p.events  # the future was regenerated
    assert delete_event(p, war.id).project == q  # and deterministically so
    assert result.warnings == ()


def test_the_past_keeps_its_ids_and_new_events_never_reuse_any_existing_id() -> None:
    p = busy()
    war = next(e for e in p.events if e.kind == K.WAR_DECLARED)
    q = delete_event(p, war.id).project
    prefix = [e for e in p.events if e.time < war.time]
    assert ids(q)[: len(prefix)] == ids(p)[: len(prefix)]
    new_ids = set(ids(q)) - set(ids(p))
    assert new_ids
    assert not new_ids & set(ids(p))  # nothing regenerated recycled an old id
    # ids keep growing past the old maximum
    biggest = max(int(i[1:]) for i in ids(p) if i.startswith("e"))
    assert all(int(i[1:]) > biggest for i in new_ids if i.startswith("e"))


def test_editing_a_fact_pins_it_and_the_world_follows_from_it() -> None:
    p = quiet()
    victim = pids(p)[0]
    when = 200.0
    extinct = dm_event(p, K.EXTINCTION, (victim,), when)
    q = insert_event(p, extinct).project
    assert_consistent(q)
    assert extinct.id in ids(q)
    stored = next(e for e in q.events if e.id == extinct.id)
    assert stored.pinned
    assert stored.source == "dm"
    assert all(victim not in e.actors for e in q.events if e.time > when)
    assert not full_replay(q).is_alive(victim)
    assert [e for e in q.events if e.time < when] == [e for e in p.events if e.time < when]


def test_pinned_events_after_the_edit_survive_when_they_still_make_sense() -> None:
    p = quiet()
    a, b, c = pids(p)
    keep = dm_event(p, K.ALLIANCE, (a, b), 400.0)
    p1 = insert_event(p, keep).project  # (re-simulates from 400)
    extinct_c = dm_event(p1, K.EXTINCTION, (c,), 100.0)
    p2 = insert_event(p1, extinct_c)
    assert p2.warnings == ()
    assert keep.id in ids(p2.project)  # a-b are unaffected by c's extinction
    assert_consistent(p2.project)


def test_a_pinned_event_that_became_impossible_is_replaced_by_a_visible_warning() -> None:
    p = quiet()
    a, b, _ = pids(p)
    alliance = dm_event(p, K.ALLIANCE, (a, b), 400.0)
    p1 = insert_event(p, alliance).project
    result = insert_event(p1, dm_event(p1, K.EXTINCTION, (a,), 100.0))
    q = result.project
    assert alliance.id not in [e.id for e in q.events if e.kind == K.ALLIANCE]  # not applied
    (warning,) = result.warnings
    assert warning.event_id == alliance.id
    assert warning.kind == K.ALLIANCE
    assert warning.time == 400.0
    assert "not a living people" in warning.reason
    note = next(e for e in q.events if e.id == warning.note_id)
    assert note.kind == K.NOTE
    assert note.time == 400.0
    assert note.payload["warning"] == "skipped_pinned_event"
    assert note.payload["skipped_event"]["id"] == alliance.id  # type: ignore[index]
    assert "WARNING" in note.text
    assert warnings_in(q) == (warning,)
    assert_consistent(q)  # the world still adds up without it


def test_a_skipped_event_is_retried_once_the_obstacle_is_removed() -> None:
    p = quiet()
    a, b, _ = pids(p)
    alliance = dm_event(p, K.ALLIANCE, (a, b), 400.0)
    p1 = insert_event(p, alliance).project
    blocker = dm_event(p1, K.EXTINCTION, (a,), 100.0)
    p2 = insert_event(p1, blocker).project
    assert warnings_in(p2)
    p3 = delete_event(p2, blocker.id)
    assert p3.warnings == ()
    assert alliance.id in [e.id for e in p3.project.events if e.kind == K.ALLIANCE]
    assert warnings_in(p3.project) == ()
    assert_consistent(p3.project)


def test_a_warning_the_dm_adopts_as_their_own_note_is_left_alone() -> None:
    p = quiet()
    a, b, _ = pids(p)
    p1 = insert_event(p, dm_event(p, K.ALLIANCE, (a, b), 400.0)).project
    p2 = insert_event(p1, dm_event(p1, K.EXTINCTION, (a,), 100.0)).project
    note = next(e for e in p2.events if e.payload.get("warning"))
    p3 = edit_event(p2, note.id, {"text": "We decided this never happened."}, mode="record").project
    p4 = reroll(p3, 0.0).project
    assert [e for e in p4.events if e.payload.get("warning")]  # still a note, not revived
    assert not any(e.kind == K.ALLIANCE and e.actors == (a, b) for e in p4.events)


def test_an_edit_that_contradicts_the_past_is_an_error_not_a_warning() -> None:
    p = quiet()
    a, b, _ = pids(p)
    extinct = dm_event(p, K.EXTINCTION, (a,), 100.0)
    p1 = insert_event(p, extinct).project
    with pytest.raises(EditConflictError, match="cannot happen"):
        insert_event(p1, dm_event(p1, K.WAR_DECLARED, (a, b), 300.0))  # a is already dead


def test_inserting_an_event_beyond_the_end_of_the_simulation_is_refused() -> None:
    p = quiet()
    with pytest.raises(EditConflictError, match="after the end of the simulated period"):
        insert_event(p, dm_event(p, K.NOTE, (), p.config.end_year + 100.0))


def test_a_pinned_event_beyond_a_shortened_simulation_is_warned_about_not_dropped() -> None:
    p = quiet()
    late = replace(dm_event(p, K.NOTE, (), 500.0), text="A late chapter.")
    with_late = insert_event(p, late).project
    shorter = with_late.modified(config=replace(with_late.config, end_year=300.0))
    assert late.id in ids(shorter)  # shortening the span alone does not touch the record
    result = reroll(shorter, 100.0)
    (warning,) = result.warnings
    assert warning.event_id == late.id
    assert "after the end of the simulated period" in warning.reason
    note = next(e for e in result.project.events if e.id == warning.note_id)
    assert note.payload["skipped_event"]["id"] == late.id  # type: ignore[index]
    assert max(e.time for e in result.project.events) <= 500.0


def test_a_forced_war_is_carried_through_and_draws_in_the_defenders_allies() -> None:
    config = ProjectConfig(
        name="q",
        seed=5,
        target_cells_per_region=60,
        end_year=700.0,
        sim=replace(QUIET, intervention_chance=1.0, alliance_duration=100000.0),
    )
    p = simulate_project(fill_peoples(project(config=config), 3))
    a, b, c = pids(p)
    p1 = insert_event(p, dm_event(p, K.ALLIANCE, (b, c), 5.0)).project
    war = dm_event(p1, K.WAR_DECLARED, (a, c), 100.0)
    q = insert_event(p1, war).project
    assert_consistent(q)
    after = [e for e in q.events if e.time >= 100.0]
    assert any(e.id == war.id for e in after)
    joined = [e for e in after if e.kind == K.WAR_DECLARED and e.payload.get("intervention")]
    assert [(e.actors, e.payload["on_behalf_of"]) for e in joined] == [((b, a), c)]
    assert any(e.kind == K.WAR_ENDED and set(e.actors) == {a, c} for e in q.events)  # it resolves


def test_moving_an_event_earlier_regenerates_from_the_earlier_time() -> None:
    p = quiet()
    note = replace(dm_event(p, K.NOTE, (), 400.0), text="A treaty is signed.")
    p1 = insert_event(p, note).project
    q = edit_event(p1, note.id, {"time": 100.0}).project
    assert_consistent(q)
    moved = next(e for e in q.events if e.id == note.id)
    assert moved.time == 100.0
    assert moved.text == "A treaty is signed."
    assert [e for e in q.events if e.time < 100.0] == [e for e in p1.events if e.time < 100.0]


def test_moving_an_event_later_regenerates_from_where_it_used_to_be() -> None:
    p = quiet()
    note = replace(dm_event(p, K.NOTE, (), 100.0), text="Moved.")
    p1 = insert_event(p, note).project
    q = edit_event(p1, note.id, {"time": 500.0}).project
    assert_consistent(q)
    assert [e for e in q.events if e.time < 100.0] == [e for e in p1.events if e.time < 100.0]
    assert next(e for e in q.events if e.id == note.id).time == 500.0


def test_a_war_edited_so_the_loser_keeps_its_land_lets_that_people_survive() -> None:
    for seed in range(40):
        p = simulate_project(
            fill_peoples(
                project(config=ProjectConfig(name="t", seed=seed, target_cells_per_region=60)), 8
            )
        )
        for i, e in enumerate(p.events[:-1]):
            nxt = p.events[i + 1]
            if (
                e.kind == K.WAR_ENDED
                and e.payload.get("regions_taken")
                and nxt.kind == K.EXTINCTION
                and nxt.time == e.time
                and nxt.actors == (e.payload["loser"],)
            ):
                loser = str(e.payload["loser"])
                payload = {**e.payload, "regions_taken": []}
                q = edit_event(p, e.id, {"payload": payload}).project
                assert_consistent(q)
                assert nxt.id not in ids(q)  # the extinction that followed is regenerated away
                assert full_replay(
                    replace(q, events=tuple(x for x in q.events if x.time <= e.time))
                ).is_alive(loser)
                return
    pytest.fail("no war that ended a people in 40 worlds")


# ---- re-rolling the future ------------------------


def test_rerolling_gives_different_futures_with_the_same_past() -> None:
    p = busy()
    futures: set[str] = set()
    for variant in range(4):
        q = reroll(p, 300.0, variant=variant).project
        assert_consistent(q)
        assert [e for e in q.events if e.time < 300.0] == [e for e in p.events if e.time < 300.0]
        futures.add(repr([e for e in q.events if e.time >= 300.0]))
        assert reroll(p, 300.0, variant=variant).project == q  # each variant is reproducible
    assert len(futures) == 4


def test_rerolling_from_the_start_keeps_the_worlds_setup() -> None:
    p = busy()
    q = reroll(p, 0.0).project
    assert [e for e in q.events if e.kind == K.FOUNDING] == [
        e for e in p.events if e.kind == K.FOUNDING
    ]
    assert_consistent(q)


def test_rerolling_keeps_pinned_events_that_still_fit_and_warns_about_the_rest() -> None:
    p = busy()
    pinned = [e for e in p.events if e.kind == K.WAR_DECLARED and e.time > 100.0][:3]
    for e in pinned:
        p = edit_event(p, e.id, {"pinned": True}, mode="record").project
    result = reroll(p, 0.0, variant=2)
    q = result.project
    assert_consistent(q)
    present = {e.id for e in q.events}
    warned = {w.event_id for w in result.warnings}
    for e in pinned:  # nothing pinned is ever silently lost
        assert e.id in present or e.id in warned
    assert warned or all(e.id in present for e in pinned)


# ---- the log shows it ------------------------


def test_warnings_are_part_of_the_saved_history_and_read_in_the_log(tmp_path: Path) -> None:
    p = quiet()
    a, b, _ = pids(p)
    p1 = insert_event(p, dm_event(p, K.ALLIANCE, (a, b), 400.0)).project
    q = insert_event(p1, dm_event(p1, K.EXTINCTION, (a,), 100.0)).project
    save_project(q, tmp_path)
    loaded = load_project(tmp_path)
    assert loaded == q
    assert warnings_in(loaded) == warnings_in(q)
    lines = render_events(loaded)
    assert any(line.startswith("WARNING: pinned alliance") for line in lines)
    assert all("{" not in line for line in lines)


def test_edited_projects_stay_valid_under_save_and_load(tmp_path: Path) -> None:
    p = busy()
    war = next(e for e in p.events if e.kind == K.WAR_DECLARED)
    q = delete_event(p, war.id).project
    save_project(q, tmp_path)
    assert load_project(tmp_path) == q
    assert json.loads((tmp_path / "project.json").read_text())["layout"] == q.layout


# ---- nothing is ever lost or corrupted, whatever the edit ------------------------


@settings(max_examples=25, deadline=None, suppress_health_check=[HealthCheck.too_slow])
@given(st.integers(0, 10**6), st.integers(0, 3), st.integers(1, 3))
def test_random_edits_never_corrupt_history_or_lose_pinned_events(
    pick: int, op: int, n_pinned: int
) -> None:
    p = busy()
    candidates = [e for e in p.events if e.kind not in (K.FOUNDING,)]
    pinned = [candidates[(pick + 37 * i) % len(candidates)] for i in range(n_pinned)]
    for e in pinned:
        p = edit_event(p, e.id, {"pinned": True}, mode="record").project
    target = candidates[pick % len(candidates)]
    if op == 0:
        result = delete_event(p, target.id)
    elif op == 1:
        result = edit_event(p, target.id, {"text": "changed"})
    elif op == 2:
        result = reroll(p, target.time, variant=pick % 5)
    else:
        result = insert_event(p, replace(dm_event(p, K.NOTE, (), target.time + 0.5), text="n"))
    q = result.project
    assert_consistent(q)
    present = {e.id for e in q.events}
    warned = {w.event_id for w in warnings_in(q)}
    removed = target.id if op == 0 else None
    for e in pinned:
        assert e.id == removed or e.id in present or e.id in warned, f"lost pinned {e.id}"
    new_warnings = {w.event_id for w in result.warnings}
    assert new_warnings <= {w.event_id for w in warnings_in(q)}  # what is reported is in the log


def test_a_hand_edited_malformed_warning_note_is_ignored_not_revived() -> None:
    p = quiet()
    garbage = replace(
        dm_event(p, K.NOTE, (), 50.0),
        text="not a real warning",
        pinned=False,
        source="sim",
        payload={"warning": "skipped_pinned_event", "skipped_event": "oops", "reason": "x"},  # type: ignore[arg-type]
    )
    broken = replace(p, events=tuple(sorted([*p.events, garbage], key=lambda e: e.time)))
    assert warnings_in(broken) == ()  # a warning with no readable original is not reported
    again = reroll(broken, 0.0).project
    assert_consistent(again)
    assert not any(e.id == garbage.id for e in again.events if e.kind != K.NOTE)
