"""Editing history: record-only edits, re-simulation, pinned facts, and warnings."""

import functools
import json
from dataclasses import replace
from pathlib import Path

import pytest
from hypothesis import HealthCheck, example, given, settings
from hypothesis import strategies as st

from cartulary.edit import (
    EditConflictError,
    all_ids,
    delete_event,
    edit_event,
    insert_event,
    new_event_id,
    reroll,
    warnings_in,
)
from cartulary.history import render_events
from cartulary.model import Event, EventKind, People, ProjectConfig, SimParams
from cartulary.project import Project, ProjectError
from cartulary.sim.run import fill_peoples, simulate_project
from cartulary.sim.state import SimContext, replay
from cartulary.storage import load_project, save_project
from sim_helpers import make_event
from test_sim_setup_run import project

K = EventKind
QUIET = SimParams(
    alliance_chance=0.0,
    trade_chance=0.0,
    war_chance=0.0,
    betrayal_chance=0.0,
    disaster_rate=0.0,
    split_chance=0.0,
    figure_chance=0.0,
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


def living_at(p: Project, time: float) -> str:
    """A people alive at ``time`` (some of a busy world's have died out by then)."""
    ctx = SimContext(p.region_map(), {x.id: x for x in p.peoples}, p.config.sim)
    state = replay(ctx, [e for e in p.ordered_events() if e.time <= time], p.config.start_year)
    return next(pid for pid in sorted(state.peoples) if state.peoples[pid].alive)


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
    with pytest.raises(EditConflictError, match="outside the simulated period"):
        insert_event(p, dm_event(p, K.NOTE, (), p.config.end_year + 100.0))
    with pytest.raises(EditConflictError, match="outside the simulated period"):
        insert_event(p, dm_event(p, K.NOTE, (), p.config.start_year - 5.0))
    with pytest.raises(EditConflictError, match="outside the simulated period"):
        insert_event(p, dm_event(p, K.NOTE, (), p.config.end_year + 1.0), mode="record")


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
            # (the next event that is not a lore place: a battlefield may be named in between)
            nxt = next((x for x in p.events[i + 1 :] if x.kind != K.PLACE), p.events[i + 1])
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
@example(pick=474, op=0, n_pinned=3)  # once crashed: a landless people awaiting a pinned extinction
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


# ---- regressions from the review of editing ------------------------


def quiet_with(people: int = 3, **sim: float) -> Project:
    config = ProjectConfig(
        name="quiet",
        seed=5,
        target_cells_per_region=60,
        end_year=600.0,
        sim=replace(QUIET, **sim),
    )
    return simulate_project(fill_peoples(project(config=config), people))


STALEMATE: dict[str, object] = {
    "outcome": "stalemate",
    "winner": None,
    "loser": None,
    "regions_taken": [],
    "casualties": {},
}


def test_a_pinned_war_between_trading_peoples_closes_the_route_first() -> None:
    p = quiet_with(alliance_duration=100000.0, trade_duration=100000.0)
    a, b, _ = pids(p)
    p1 = insert_event(p, dm_event(p, K.TRADE, (a, b), 5.0, action="open")).project
    war = dm_event(p1, K.WAR_DECLARED, (a, b), 100.0)
    result = insert_event(p1, war)
    assert result.warnings == ()
    at_100 = [e for e in result.project.events if e.time == 100.0]
    assert [(e.kind, e.payload.get("reason")) for e in at_100][:2] == [
        (K.TRADE, "war"),
        (K.WAR_DECLARED, None),
    ]
    assert_consistent(result.project)
    # and it still holds when an earlier edit makes the world regenerate around it
    again = reroll(result.project, 50.0)
    assert again.warnings == ()
    assert war.id in ids(again.project)


def test_a_pinned_war_between_allies_breaks_the_treaty_first() -> None:
    p = quiet_with(alliance_duration=100000.0, trade_duration=100000.0)
    a, b, _ = pids(p)
    p1 = insert_event(p, dm_event(p, K.ALLIANCE, (a, b), 5.0)).project
    war = dm_event(p1, K.WAR_DECLARED, (a, b), 100.0)
    result = insert_event(p1, war)
    assert result.warnings == ()
    at_100 = [e for e in result.project.events if e.time == 100.0]
    assert [e.kind for e in at_100][:2] == [K.TREATY_BROKEN, K.WAR_DECLARED]
    assert at_100[0].payload["reason"] == "war"
    assert_consistent(result.project)


def test_a_pinned_war_ending_is_not_pre_empted_by_a_regenerated_one() -> None:
    p = quiet()
    a, b, _ = pids(p)
    p1 = insert_event(p, dm_event(p, K.WAR_DECLARED, (a, b), 100.0), mode="record").project
    end = dm_event(p1, K.WAR_ENDED, (a, b), 130.0, **STALEMATE)
    p2 = insert_event(p1, end, mode="record").project
    for variant in range(15):
        result = reroll(p2, 50.0, variant=variant)
        assert result.warnings == (), variant
        assert end.id in ids(result.project)


def test_an_impossible_pinned_ending_does_not_leave_the_war_open_forever() -> None:
    p = quiet()
    a, b, _ = pids(p)
    p1 = insert_event(p, dm_event(p, K.WAR_DECLARED, (a, b), 100.0)).project
    wrong_order = dm_event(p1, K.WAR_ENDED, (b, a), 110.0, **STALEMATE)  # (b, a) never attacked
    pinned = replace(wrong_order, pinned=True, source="dm")
    with_bad = replace(p1, events=tuple(sorted([*p1.events, pinned], key=lambda e: e.time)))
    result = reroll(with_bad, 50.0)
    assert [w.event_id for w in result.warnings] == [pinned.id]
    assert any(e.kind == K.WAR_ENDED and e.id != pinned.id for e in result.project.events)
    assert not full_replay(result.project).wars  # the war was ended anyway


def test_the_engine_does_not_pre_empt_a_pinned_alliance() -> None:
    base = quiet()
    hot = base.modified(
        config=replace(base.config, sim=replace(base.config.sim, alliance_chance=1.0))
    )
    a, b, _ = pids(hot)
    p1 = insert_event(hot, dm_event(hot, K.ALLIANCE, (a, b), 300.0)).project
    for variant in range(10):
        result = reroll(p1, 100.0, variant=variant)
        assert result.warnings == (), variant


def test_new_event_ids_avoid_ids_kept_inside_warnings() -> None:
    p = quiet()
    a, b, _ = pids(p)
    alliance = dm_event(p, K.ALLIANCE, (a, b), 400.0)
    p1 = insert_event(p, alliance).project
    p2 = insert_event(p1, dm_event(p1, K.EXTINCTION, (a,), 100.0)).project
    assert warnings_in(p2)
    assert new_event_id(p2) != alliance.id
    with pytest.raises(ProjectError, match="already exists"):
        insert_event(p2, replace(make_event(K.NOTE), id=alliance.id))


def test_harmless_edits_default_to_record_mode_and_fact_edits_regenerate() -> None:
    p = busy()
    target = p.events[5]
    text_only = edit_event(p, target.id, {"text": "just words"}).project
    assert [e.id for e in text_only.events] == ids(p)  # nothing regenerated
    assert text_only.events[6:] == p.events[6:]
    pin_only = edit_event(p, target.id, {"pinned": True}).project
    assert pin_only.events[6:] == p.events[6:]
    war = next(e for e in p.events if e.kind == K.WAR_DECLARED and e.time > 100.0)
    changed = edit_event(p, war.id, {"time": war.time + 0.001}).project
    assert changed.events != p.events  # a fact edit re-simulates by default


def test_the_first_region_ids_in_a_project_record_the_layout() -> None:
    bare = fill_peoples(project(), 3)
    assert bare.layout is None
    region = 4
    founding = dm_event(bare, K.FOUNDING, (bare.peoples[0].id,), 0.0, population=300)
    founding = replace(founding, region=region)
    result = insert_event(bare, founding, mode="record")
    assert result.project.layout == bare.region_map().fingerprint()
    assert result.project.layout_status() == "ok"


def test_unpinning_really_unpins() -> None:
    p = quiet()
    note = replace(dm_event(p, K.NOTE, (), 200.0), text="Fleeting.")
    p1 = insert_event(p, note).project
    kept = reroll(p1, 100.0).project
    assert note.id in ids(kept)  # pinned: survives
    p2 = edit_event(p1, note.id, {"pinned": False}).project
    gone = reroll(p2, 100.0).project
    assert note.id not in ids(gone)  # unpinned: regenerated away like any simulated event


def test_malformed_warning_notes_do_not_crash_anything() -> None:
    p = quiet()
    bad_payloads = [
        {"warning": "skipped_pinned_event", "skipped_event": {"id": "x"}},
        {
            "warning": "skipped_pinned_event",
            "skipped_event": {"id": "x", "kind": "nope", "time": 1},
        },
        {
            "warning": "skipped_pinned_event",
            "skipped_event": {"id": "x", "kind": "note", "time": "soon"},
        },
        {"warning": "skipped_pinned_event", "skipped_event": None},
    ]
    for i, payload in enumerate(bad_payloads):
        note = replace(
            dm_event(p, K.NOTE, (), 50.0 + i),
            text="odd",
            pinned=False,
            source="sim",
            payload=payload,  # type: ignore[arg-type]
        )
        broken = replace(p, events=tuple(sorted([*p.events, note], key=lambda e: e.time)))
        assert warnings_in(broken) == ()
        assert_consistent(reroll(broken, 0.0).project)


def test_a_warning_whose_original_lies_before_the_cut_stays_a_note() -> None:
    p = quiet()
    original = replace(make_event(K.NOTE), id="old1", time=10.0, text="old")
    note = replace(
        dm_event(p, K.NOTE, (), 300.0),
        text="WARNING: old",
        pinned=False,
        source="sim",
        payload={
            "warning": "skipped_pinned_event",
            "reason": "r",
            "skipped_event": json.loads(
                json.dumps(
                    {
                        "id": "old1",
                        "time": 10.0,
                        "kind": "note",
                        "actors": [],
                        "region": None,
                        "text": "old",
                        "payload": {},
                        "pinned": True,
                        "source": "dm",
                    }
                )
            ),
        },  # type: ignore[arg-type]
    )
    del original
    with_note = replace(p, events=tuple(sorted([*p.events, note], key=lambda e: e.time)))
    result = reroll(with_note, 200.0)  # the original (t=10) is before the cut: cannot be retried
    assert note.id in ids(result.project)


def test_rerolling_from_a_non_finite_time_is_a_clean_error() -> None:
    for bad in (float("nan"), float("inf"), float("-inf")):
        with pytest.raises(ProjectError, match="finite"):
            reroll(busy(), bad)


def test_json_friendly_values_are_accepted_for_kind_and_actors() -> None:
    p = quiet()
    a = pids(p)[0]
    note = replace(dm_event(p, K.NOTE, (), 100.0), text="n")
    p1 = insert_event(p, note).project
    q = edit_event(p1, note.id, {"kind": "note", "actors": [a], "text": "with an actor"}).project
    edited = next(e for e in q.events if e.id == note.id)
    assert edited.kind == K.NOTE
    assert edited.actors == (a,)


def test_an_edit_that_wins_a_tie_on_time_goes_before_the_pinned_event_there() -> None:
    p = quiet()
    pinned = replace(dm_event(p, K.NOTE, (), 300.0), text="pinned")
    p1 = insert_event(p, pinned).project
    mover = replace(dm_event(p1, K.NOTE, (), 100.0), text="mover")
    p2 = insert_event(p1, mover).project
    q = edit_event(p2, mover.id, {"time": 300.0}).project
    order = [e.id for e in q.events if e.id in {pinned.id, mover.id}]
    assert order == [mover.id, pinned.id]


def test_a_record_edit_moving_an_event_earlier_keeps_chronological_order() -> None:
    p = quiet()
    early = replace(dm_event(p, K.NOTE, (), 10.0), text="early")
    with_early = insert_event(p, early, mode="record").project
    late = replace(dm_event(with_early, K.NOTE, (), 500.0), text="late")
    p1 = insert_event(with_early, late, mode="record").project
    q = edit_event(p1, late.id, {"time": 5.0}, mode="record").project
    assert_consistent(q)
    assert [e.id for e in q.events if e.id in {early.id, late.id}] == [late.id, early.id]


def test_record_edits_range_check_region_ids_that_do_not_affect_replay() -> None:
    p = quiet()
    note = replace(dm_event(p, K.NOTE, (), 10.0), text="n")
    p1 = insert_event(p, note, mode="record").project
    with pytest.raises(ProjectError, match="has region 99999"):
        edit_event(p1, note.id, {"region": 99999}, mode="record")


# ---- what a resumed engine must go on to do ------------------------


def test_after_a_cut_treaties_and_routes_lapse_wars_end_and_peoples_keep_acting() -> None:
    p = quiet_with(alliance_duration=40.0, trade_duration=40.0)
    a, b, c = pids(p)
    p1 = insert_event(p, dm_event(p, K.ALLIANCE, (a, b), 5.0)).project
    p2 = insert_event(p1, dm_event(p1, K.TRADE, (b, c), 5.0, action="open")).project
    p3 = insert_event(p2, dm_event(p2, K.WAR_DECLARED, (a, c), 6.0)).project
    result = reroll(p3, 6.5)
    after = [e for e in result.project.events if e.time > 6.5]
    kinds = {(e.kind, e.payload.get("reason")) for e in after}
    assert (K.TREATY_BROKEN, "lapsed") in kinds  # the alliance's lapse was rescheduled
    assert (K.TRADE, "lapsed") in kinds  # so was the route's
    assert any(e.kind == K.WAR_ENDED for e in after)  # and the war that was open at the cut
    assert any(e.kind == K.EXPANSION for e in after)  # peoples go on acting after the cut


def test_disasters_resume_after_a_cut() -> None:
    p = quiet_with(disaster_rate=40.0)
    after = [e for e in reroll(p, 50.0).project.events if e.time > 50.0]
    assert any(e.kind == K.DISASTER for e in after)


def test_a_pinned_ending_to_a_war_that_was_open_at_the_cut_wipes_out_a_landless_loser() -> None:
    p = quiet()
    a, _, c = pids(p)
    p1 = insert_event(p, dm_event(p, K.WAR_DECLARED, (a, c), 100.0)).project
    held = sorted(
        full_replay(replace(p1, events=tuple(e for e in p1.events if e.time <= 100.0))).regions_of[
            c
        ]
    )
    end = dm_event(
        p1,
        K.WAR_ENDED,
        (a, c),
        100.5,
        outcome="attacker_victory",
        winner=a,
        loser=c,
        regions_taken=held,
        casualties={c: 0.1},
    )
    result = insert_event(p1, end)
    q = result.project
    assert result.warnings == ()
    extinct = [e for e in q.events if e.kind == K.EXTINCTION and e.actors == (c,)]
    assert extinct
    assert (
        extinct[0].time == 100.5
    )  # a forced war ending triggers the same check as a generated one


def test_a_forced_intervention_does_not_call_in_further_allies() -> None:
    config = ProjectConfig(
        name="q",
        seed=5,
        target_cells_per_region=60,
        end_year=400.0,
        sim=replace(QUIET, intervention_chance=1.0, alliance_duration=100000.0),
    )
    p = simulate_project(fill_peoples(project(config=config), 4))
    a, b, c, d = pids(p)
    p1 = insert_event(p, dm_event(p, K.ALLIANCE, (b, d), 5.0)).project
    war = dm_event(p1, K.WAR_DECLARED, (b, a), 100.0, intervention=True, on_behalf_of=c)
    q = insert_event(p1, war).project
    joined = [
        e for e in q.events if e.time == 100.0 and e.payload.get("intervention") and e.id != war.id
    ]
    assert joined == []  # an intervention war pulls in nobody else


def test_a_pinned_founding_makes_a_new_people_start_acting() -> None:
    config = ProjectConfig(
        name="short", seed=5, target_cells_per_region=60, sim=QUIET, end_year=20.0
    )
    short = simulate_project(fill_peoples(project(config=config), 2))
    newcomer = People(id="newcomers", name="Newcomers")
    with_people = replace(short, peoples=(*short.peoples, newcomer))
    owned = {r for rs in full_replay(short).regions_of.values() for r in rs}
    free = next(r for r in range(len(short.region_map().regions)) if r not in owned)
    founding = replace(
        dm_event(with_people, K.FOUNDING, ("newcomers",), 10.0, population=300), region=free
    )
    founded = insert_event(with_people, founding).project
    longer = founded.modified(config=replace(founded.config, end_year=600.0))
    q = reroll(longer, 12.0).project
    assert_consistent(q)
    assert any(e.kind == K.EXPANSION and e.actors == ("newcomers",) for e in q.events)


def test_a_war_open_at_the_cut_is_not_ended_early_by_a_regenerated_resolution() -> None:
    p = quiet()
    a, b, _ = pids(p)
    p1 = insert_event(p, dm_event(p, K.WAR_DECLARED, (a, b), 100.0), mode="record").project
    end = dm_event(p1, K.WAR_ENDED, (a, b), 160.0, **STALEMATE)
    p2 = insert_event(p1, end, mode="record").project
    for variant in range(15):
        result = reroll(p2, 110.0, variant=variant)  # the war is open at the cut
        assert result.warnings == (), variant
        assert end.id in ids(result.project)


def test_the_engine_leaves_a_people_alone_whose_pinned_extinction_is_pending() -> None:
    from cartulary.sim.engine import _Engine  # pyright: ignore[reportPrivateUsage]

    p = quiet()
    victim = pids(p)[0]
    ctx = SimContext(
        p.region_map(),
        {x.id: x for x in p.peoples},
        replace(p.config.sim, min_viable_population=1e6),
    )
    import random

    def engine() -> _Engine:
        e = _Engine(ctx, random.Random(0), 0.0, 100.0)
        e.state.apply(make_event(K.FOUNDING, (victim,), region=0, population=500))
        return e

    plain = engine()
    assert plain._dies_out(victim, 1.0)  # pyright: ignore[reportPrivateUsage]  # unviable: dies out
    reserved = engine()
    reserved.pending["extinct"].add(frozenset((victim,)))
    assert not reserved._dies_out(victim, 1.0)  # pyright: ignore[reportPrivateUsage]
    assert reserved.events == []  # the pinned extinction will be the one that happens


def test_engine_ids_never_collide_with_ids_kept_inside_warning_notes() -> None:
    p = quiet()
    skipped: dict[str, object] = {
        "id": "e999990",
        "time": 10.0,  # before the cut: it stays inside the note, never revived
        "kind": "note",
        "actors": [],
        "region": None,
        "text": "kept in a note",
        "payload": {},
        "pinned": True,
        "source": "dm",
    }
    note = replace(
        dm_event(p, K.NOTE, (), 300.0),
        text="WARNING",
        pinned=False,
        source="sim",
        payload={"warning": "skipped_pinned_event", "reason": "r", "skipped_event": skipped},  # type: ignore[arg-type]
    )
    with_note = replace(p, events=tuple(sorted([*p.events, note], key=lambda e: e.time)))
    q = reroll(with_note, 100.0).project
    fresh = [int(i[1:]) for i in ids(q) if i.startswith("e") and i not in ids(with_note)]
    assert fresh
    assert min(fresh) > 999990  # ids continue past the highest id in use, including inside notes
    assert_consistent(q)


def test_a_landless_people_awaiting_a_pinned_extinction_does_not_crash_the_engine() -> None:
    import random

    from cartulary.sim.engine import _Engine  # pyright: ignore[reportPrivateUsage]

    p = quiet()
    victim = pids(p)[0]
    ctx = SimContext(p.region_map(), {x.id: x for x in p.peoples}, p.config.sim)
    engine = _Engine(ctx, random.Random(0), 0.0, 100.0)
    engine.state.apply(make_event(K.FOUNDING, (victim,), region=0, population=500))
    ruin = Event(
        id="ruin",
        time=1.0,
        kind=K.DISASTER,
        actors=(victim,),
        region=0,
        payload={
            "type": "flood",
            "severity": 0.9,
            "regions": [0],
            "casualties": {},
            "lost_regions": [0],
        },  # type: ignore[arg-type]
    )
    engine.state.apply(ruin)
    assert engine.state.is_alive(victim)
    assert engine.state.capacity_of(victim) == 0.0
    engine.pending["extinct"].add(frozenset((victim,)))
    engine._act(victim, 2.0)  # pyright: ignore[reportPrivateUsage]
    assert engine.events == []  # nothing to decide; the pinned extinction will end it


def test_malformed_pinned_events_are_refused_not_crashed_on() -> None:
    p = quiet()
    a = pids(p)[0]
    for actors in ((), (a,), (a, a)):
        with pytest.raises((EditConflictError, ProjectError, ValueError)):
            insert_event(
                p, replace(dm_event(p, K.NOTE, (), 100.0), kind=K.WAR_DECLARED, actors=actors)
            )


def test_reroll_times_are_bounded_and_an_unknown_id_is_a_typed_error() -> None:
    from cartulary.project import EventNotFoundError

    p = quiet()
    for bad in (-1e300, 1e300):
        with pytest.raises(ProjectError, match="finite year"):
            reroll(p, bad)
    with pytest.raises(EventNotFoundError):
        delete_event(p, "nope")
    assert reroll(p, -50.0).project  # before the first year simply means "from the start"


def test_new_event_ids_are_not_reused_after_a_delete() -> None:
    p = quiet()
    a, b, _ = pids(p)
    first = dm_event(p, K.NOTE, (a, b), 400.0)
    p1 = insert_event(p, first).project
    second = dm_event(p1, K.NOTE, (a,), 450.0)
    p2 = insert_event(p1, second).project
    p3 = delete_event(p2, first.id, mode="record").project
    assert new_event_id(p3) not in {first.id, second.id}
    assert new_event_id(p3) > second.id


def test_an_impossible_pinned_war_does_not_break_the_treaty_it_would_have_ended() -> None:
    import random

    from cartulary.sim.engine import _Engine  # pyright: ignore[reportPrivateUsage]

    p = quiet()
    a, b, _ = pids(p)
    ctx = SimContext(p.region_map(), {x.id: x for x in p.peoples}, p.config.sim)
    foundings = [e for e in p.events if e.kind == K.FOUNDING]
    state = replay(ctx, foundings, p.config.start_year)
    alliance = dm_event(p, K.ALLIANCE, (a, b), 100.0)
    bad_war = replace(dm_event(p, K.WAR_DECLARED, (a, b), 200.0, intervention="yes"), id="dm000009")
    engine = _Engine(ctx, random.Random(1), 0.0, 600.0)
    result = engine.resume(
        state,
        from_time=0.0,
        reserved_ids=all_ids(p) | {alliance.id, bad_war.id},
        forced=[alliance, bad_war],
    )
    assert any(e.payload.get("warning") == "skipped_pinned_event" for e in result.events)
    ended_by_war = [
        e for e in result.events if e.kind == K.TREATY_BROKEN and e.payload.get("reason") == "war"
    ]
    assert ended_by_war == []
    assert any(e.id == alliance.id for e in result.events)


def test_a_plague_with_only_landless_survivors_does_nothing_instead_of_crashing() -> None:
    import random

    from cartulary.sim.engine import _Engine  # pyright: ignore[reportPrivateUsage]

    p = quiet()
    ctx = SimContext(p.region_map(), {x.id: x for x in p.peoples}, p.config.sim)
    engine = _Engine(ctx, random.Random(1), p.config.start_year, p.config.end_year)
    founding = next(e for e in p.events if e.kind == K.FOUNDING)
    engine.state.apply(founding)
    engine.state.regions_of[founding.actors[0]].clear()  # alive, but without any land
    engine._plague(10.0)  # pyright: ignore[reportPrivateUsage]
    assert engine.events == []


def test_a_pinned_settlement_into_new_ruins_is_skipped_with_a_warning_then_retried() -> None:
    p = quiet()
    a = pids(p)[0]
    early = replay(
        SimContext(p.region_map(), {x.id: x for x in p.peoples}, p.config.sim),
        [e for e in p.ordered_events() if e.time <= 20.0],
        p.config.start_year,
    )
    target = next(r for r, owner in enumerate(early.owner) if owner is None)
    settle = dm_event(p, K.EXPANSION, (a,), 20.0, region=target)
    settle = replace(settle, region=target)
    p1 = insert_event(p, settle).project
    assert settle.id in ids(p1)

    ruin = dm_event(p1, K.DISASTER, (), 10.0, type="flood", severity=0.5, regions=[target])
    ruin = replace(ruin, region=target, payload={**ruin.payload, "ruins": {str(target): 70.0}})
    result = insert_event(p1, ruin)
    (warning,) = result.warnings
    assert warning.event_id == settle.id
    assert "ruins" in warning.reason
    assert settle.id not in [e.id for e in result.project.events if e.kind == K.EXPANSION]
    assert_consistent(result.project)

    retried = delete_event(result.project, ruin.id)  # the obstacle is gone: it happens again
    assert retried.warnings == ()
    assert settle.id in ids(retried.project)
    assert_consistent(retried.project)


def test_wars_keep_distinct_names_across_a_reroll() -> None:
    p = busy()
    cut = p.config.end_year / 3
    names: list[str] = []
    for event in reroll(p, cut).project.events:
        opens = event.kind == K.WAR_DECLARED and not event.payload.get("intervention")
        civil = event.kind == K.SPLIT and event.payload.get("cause") == "civil_war"
        name = event.payload.get("war_name")
        if (opens or civil) and isinstance(name, str):
            names.append(name)
    assert len(names) >= 3
    assert len(set(names)) == len(names)


def test_rulers_stay_continuous_and_unique_across_a_reroll() -> None:
    p = busy()
    rerolled = reroll(p, p.config.end_year / 3).project
    ctx = SimContext(
        rerolled.region_map(), {x.id: x for x in rerolled.peoples}, rerolled.config.sim
    )
    state = replay(ctx, rerolled.ordered_events(), rerolled.config.start_year)
    for pid, people in state.peoples.items():
        assert (pid in state.rulers) == people.alive
    figures = [e.payload["figure"] for e in rerolled.events if e.kind == K.SUCCESSION]
    ids = [f["id"] for f in figures if isinstance(f, dict)]  # (every figure is an object)
    assert len(set(ids)) == len(ids)
    # reigns keep ending after the cut: no living people has had one ruler for over 60 years
    end = rerolled.config.end_year
    for pid, ruler in state.rulers.items():
        assert end - ruler.since <= 60.0, f"{pid} has had the same ruler since {ruler.since}"
    assert_consistent(rerolled)


def test_a_dm_ruler_takes_the_throne_and_the_old_reigns_timer_does_nothing() -> None:
    p = quiet()
    a, _, _ = pids(p)
    mine = dm_event(
        p,
        K.SUCCESSION,
        (a,),
        100.0,
        figure={"id": "dm-hero", "name": "Hero", "epithet": "the Chosen"},
        reason="usurpation",
    )
    edited = insert_event(p, mine).project
    state = replay(
        SimContext(edited.region_map(), {x.id: x for x in edited.peoples}, edited.config.sim),
        edited.ordered_events(),
        edited.config.start_year,
    )
    line = [e for e in edited.ordered_events() if e.kind == K.SUCCESSION and e.actors[0] == a]
    after = [e for e in line if e.time > 100.0]
    assert any(e.id == mine.id for e in line)
    assert after, "the DM's ruler eventually gets an heir"
    assert after[0].payload["predecessor"] == "dm-hero"
    assert 20.0 <= after[0].time - 100.0 <= 60.0
    assert state.rulers[a].since >= 100.0
    assert_consistent(edited)


def test_editing_a_succession_makes_a_key_figure_and_the_engine_leaves_it_be() -> None:
    p = quiet_with(figure_chance=1.0)
    a = pids(p)[0]
    line = [e for e in p.events if e.kind == K.SUCCESSION and e.actors[0] == a]
    target = line[1]
    figure = {**target.payload["figure"], "gift": "builder", "renown": 0.9}  # type: ignore[dict-item]
    patch: dict[str, object] = {"payload": {**target.payload, "figure": figure}}
    edited = edit_event(p, target.id, patch, mode="record").project
    kept = next(e for e in edited.events if e.id == target.id)
    assert kept.pinned
    assert kept.payload["figure"]["gift"] == "builder"  # type: ignore[index]
    moved = edit_event(edited, kept.id, {"time": kept.time + 0.5}, mode="resimulate").project
    here = [e for e in moved.events if e.kind == K.SUCCESSION and e.actors[0] == a]
    assert sum(1 for e in here if abs(e.time - (kept.time + 0.5)) < 1e-9) == 1  # (not crowned over)
    assert_consistent(moved)


def test_adding_a_ruler_does_not_change_the_wars_that_follow() -> None:
    from test_sim_hardening import decisions_digest

    p = busy()
    t = p.config.end_year / 4
    a = living_at(p, t)

    def crowned(ident: str, name: str) -> Project:
        figure = {"id": ident, "name": name}
        crown = replace(
            dm_event(p, K.SUCCESSION, (a,), t, figure=figure, reason="heir"), id=f"dm-{ident}"
        )  # (distinct event ids: the seed must not depend on them)
        return insert_event(p, crown).project

    one, two = crowned("dm-a", "Alpha"), crowned("dm-b", "Beta")
    assert one.events != two.events  # different rulers...
    assert decisions_digest(one.ordered_events()) == decisions_digest(two.ordered_events())
    assert_consistent(one)


# ---- renaming lore ----------------------------------------------------------------------------


def lore_world() -> Project:
    from test_split_project import splitting

    return splitting()


def find_nested(project: Project, key: str) -> dict[str, object]:
    for e in project.ordered_events():
        found = e.payload.get(key)
        if isinstance(found, dict) and found.get("name") and found.get("id"):
            return dict(found)
    pytest.fail(f"the fixture history has no {key}: these tests need one")


def test_renaming_a_place_rewrites_its_payload_and_every_text_that_mentions_it() -> None:
    from cartulary.edit import rename_lore

    project = lore_world()
    place = find_nested(project, "place")
    old, ident = str(place["name"]), str(place["id"])
    result = rename_lore(project, "place", ident, "  Brightwater   Keep ")
    renamed = result.project
    assert old not in {
        str(e.payload["place"]["name"])  # type: ignore[index]  # (a place payload is a dict)
        for e in renamed.events
        if isinstance(e.payload.get("place"), dict)
    }
    assert not any(old in e.text for e in renamed.events)
    mentions = [e for e in renamed.events if "Brightwater Keep" in e.text]
    assert mentions
    founding = next(
        e for e in renamed.events if isinstance(e.payload.get("place"), dict)
        and e.payload["place"]["id"] == ident  # type: ignore[index]
    )  # fmt: skip
    assert founding.pinned
    assert founding.source == "dm"


def test_renaming_a_war_changes_both_its_events_but_pins_nothing() -> None:
    from cartulary.edit import rename_lore

    project = lore_world()
    named = [e for e in project.ordered_events() if isinstance(e.payload.get("war_name"), str)]
    assert named, "the fixture history has no named war: this test needs one"
    old = str(named[0].payload["war_name"])
    renamed = rename_lore(project, "war", old, "War of the Test").project
    after = [e for e in renamed.events if e.payload.get("war_name") == "War of the Test"]
    assert len(after) == sum(e.payload.get("war_name") == old for e in named)
    assert not any(e.payload.get("war_name") == old for e in renamed.events)
    assert not any(e.pinned for e in after)


def test_rename_refuses_bad_names_duplicates_and_unknown_things() -> None:
    from cartulary.edit import rename_lore

    project = lore_world()
    place = find_nested(project, "place")
    ident = str(place["id"])
    for bad in ("", "   ", "x" * 500, "{people:a}", "bell\x07"):
        with pytest.raises(ProjectError):
            rename_lore(project, "place", ident, bad)
    with pytest.raises(ProjectError):
        rename_lore(project, "place", "plc-nope", "Fine Name")
    with pytest.raises(ProjectError):
        rename_lore(project, "king", ident, "Fine Name")
    same = rename_lore(project, "place", ident, str(place["name"]))
    assert same.project.events == project.events


def test_a_name_with_a_line_break_is_stored_on_one_line() -> None:
    from cartulary.edit import rename_lore

    project = lore_world()
    ident = str(find_nested(project, "place")["id"])
    renamed = rename_lore(project, "place", ident, "Two\nLines").project
    assert any("Two Lines" in e.text for e in renamed.events)


def test_rename_only_replaces_whole_names_in_text() -> None:
    from cartulary.edit import rename_lore

    project = lore_world()
    place = find_nested(project, "place")
    ident, old = str(place["id"]), str(place["name"])
    marker = Event(
        id="zz-marker",
        time=project.events[0].time,
        kind=EventKind.NOTE,
        actors=(),
        text=f"{old}ward and {old}. Also x{old}y.",
    )
    seeded = project.evolve(events=(*project.events, marker))
    renamed = rename_lore(seeded, "place", ident, "Newname").project
    text = next(e.text for e in renamed.events if e.id == "zz-marker")
    assert text == f"{old}ward and Newname. Also x{old}y."
