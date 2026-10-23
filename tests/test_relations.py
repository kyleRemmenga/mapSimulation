"""Relationship tallies derived from events and the replayed state."""

from mapsimulation.history import key_events
from mapsimulation.model import Event, EventKind
from mapsimulation.relations import relations
from mapsimulation.sim.state import WorldState
from sim_helpers import make_ctx, make_event, make_event_with, make_people

K = EventKind


def run(*events: Event) -> tuple[list[Event], WorldState]:
    peoples = tuple(make_people(pid) for pid in "abc")
    state = WorldState(make_ctx(width=30, height=10, target=40, peoples=peoples), 0.0)
    for e in events:
        state.apply(e)
    return list(events), state


def founded() -> list[Event]:
    return [make_event(K.FOUNDING, (pid,), region=i, population=500) for i, pid in enumerate("abc")]


def test_a_war_is_tallied_with_its_winner_and_is_no_longer_current() -> None:
    events, state = run(
        *founded(),
        make_event(K.WAR_DECLARED, ("b", "a"), time=5),
        make_event(
            K.WAR_ENDED,
            ("b", "a"),
            time=9,
            outcome="attacker_victory",
            winner="b",
            loser="a",
        ),
    )
    (rel,) = relations(events, state)
    assert (rel.a, rel.b) == ("a", "b")  # one record per pair, sorted
    assert rel.wars == 1
    assert rel.wins == {"b": 1}
    assert not rel.at_war
    assert (rel.first_contact, rel.last_contact) == (5, 9)


def test_an_open_war_is_current() -> None:
    events, state = run(*founded(), make_event(K.WAR_DECLARED, ("a", "c"), time=2))
    (rel,) = relations(events, state)
    assert rel.at_war
    assert rel.wars == 1
    assert rel.stalemates == 0


def test_repeated_wars_and_stalemates_accumulate_for_one_pair() -> None:
    def ended(time: float, outcome: str, **who: str) -> Event:
        payload: dict[str, object] = {"outcome": outcome, **who}
        return make_event_with(K.WAR_ENDED, ("a", "b"), time, payload)

    events, state = run(
        *founded(),
        make_event(K.WAR_DECLARED, ("a", "b"), time=1),
        ended(2, "stalemate"),
        make_event(K.WAR_DECLARED, ("a", "b"), time=3),
        ended(4, "defender_victory", winner="b", loser="a"),
        make_event(K.WAR_DECLARED, ("a", "b"), time=5),
        ended(6, "defender_victory", winner="b", loser="a"),
    )
    (rel,) = relations(events, state)
    assert (rel.wars, rel.stalemates, rel.wins) == (3, 1, {"b": 2})


def test_trade_routes_and_closures_are_contact_but_only_openings_count() -> None:
    events, state = run(
        *founded(),
        make_event(K.TRADE, ("a", "b"), time=1, action="open"),
        make_event(K.TRADE, ("a", "b"), time=4, action="close", reason="x"),
    )
    (rel,) = relations(events, state)
    assert rel.routes == 1
    assert not rel.trading
    assert (rel.first_contact, rel.last_contact) == (1, 4)


def test_a_people_that_dies_out_no_longer_has_current_ties_but_keeps_its_tally() -> None:
    events, state = run(
        *founded(),
        make_event(K.ALLIANCE, ("a", "b"), time=1),
        make_event(K.EXTINCTION, ("b",), time=2),
    )
    (rel,) = relations(events, state)
    assert rel.alliances == 1
    assert not rel.allied


def test_dealings_only_events_create_records() -> None:
    events, state = run(
        *founded(),
        make_event(K.EXPANSION, ("a",), time=1, region=5),
        make_event(K.DISASTER, ("a", "b"), time=2, region=0, type="flood", severity=0.1),
    )
    assert relations(events, state) == []


def test_alliance_betrayal_and_trade_are_attributed() -> None:
    events, state = run(
        *founded(),
        make_event(K.ALLIANCE, ("a", "b"), time=1),
        make_event(K.TRADE, ("a", "c"), time=2, action="open"),
        make_event(K.TREATY_BROKEN, ("b", "a"), time=3, reason="betrayal"),
    )
    by_pair = {(r.a, r.b): r for r in relations(events, state)}
    ab, ac = by_pair[("a", "b")], by_pair[("a", "c")]
    assert ab.alliances == 1
    assert ab.betrayals == {"b": 1}
    assert not ab.allied
    assert ac.routes == 1
    assert ac.trading


def test_filter_by_people_and_unrelated_events_are_ignored() -> None:
    events, state = run(
        *founded(),
        make_event(K.ALLIANCE, ("a", "b"), time=1),
        make_event(K.ALLIANCE, ("b", "c"), time=2),
    )
    only_a = relations(events, state, "a")
    assert [(r.a, r.b) for r in only_a] == [("a", "b")]
    assert [(r.a, r.b) for r in relations(events, state, "b")] == [("a", "b"), ("b", "c")]
    assert relations([], state) == []


def test_a_vassalage_is_tallied_and_names_the_suzerain_while_it_lasts() -> None:
    events, state = run(
        *founded(),
        make_event(K.VASSAL, ("a", "b"), time=5, action="submit", reason="conquest"),
    )
    (rel,) = relations(events, state)
    assert (rel.vassalages, rel.suzerain) == (1, "a")
    events, state = run(*events, make_event(K.VASSAL, ("a", "b"), time=9, action="release"))
    (rel,) = relations(events, state)
    assert (rel.vassalages, rel.suzerain) == (1, None)  # (a past vassalage is still a dealing)
    reversed_, state = run(
        *founded(), make_event(K.VASSAL, ("b", "a"), time=5, action="submit", reason="conquest")
    )
    (rel,) = relations(reversed_, state)
    assert rel.suzerain == "b"  # (whichever sorts first, the suzerain is named, not the pair order)


def test_a_people_bowing_or_rising_is_a_highlight_but_a_release_is_not() -> None:
    events, _ = run(
        *founded(),
        make_event(K.VASSAL, ("a", "b"), time=2, action="submit"),
        make_event(K.VASSAL, ("a", "b"), time=3, action="release", reason="freed"),
        make_event(K.VASSAL, ("a", "c"), time=4, action="submit"),
        make_event(K.VASSAL, ("a", "c"), time=5, action="release", reason="revolt"),
    )
    shown = [(e.kind, e.time) for e in key_events(tuple(events), "a")]
    assert shown == [(K.FOUNDING, 0.0), (K.VASSAL, 2), (K.VASSAL, 4), (K.VASSAL, 5)]


def test_key_events_keep_turning_points_and_drop_routine_ones() -> None:
    events, _ = run(
        *founded(),
        make_event(K.EXPANSION, ("a",), time=1, region=3),
        make_event(K.ALLIANCE, ("a", "b"), time=2),
        make_event(K.ALLIANCE, ("b", "c"), time=2.5),
        make_event(K.TREATY_BROKEN, ("b", "c"), time=3, reason="lapsed"),
        make_event(K.TREATY_BROKEN, ("b", "a"), time=4, reason="betrayal"),
        make_event(K.TRADE, ("a", "c"), time=5, action="open"),
        make_event(K.DISASTER, ("a",), time=6, region=0, type="flood", severity=0.2),
        make_event(K.DISASTER, ("a",), time=7, region=0, type="flood", severity=0.9),
    )
    kinds = [(e.kind, e.time) for e in key_events(tuple(events), "a")]
    assert kinds == [(K.FOUNDING, 0.0), (K.ALLIANCE, 2), (K.TREATY_BROKEN, 4), (K.DISASTER, 7)]


def test_the_open_wars_name_and_cause_are_reported_until_it_ends() -> None:
    declared = make_event(
        K.WAR_DECLARED, ("a", "b"), time=2, war_name="War of Tests", cause="grudge"
    )
    events, state = run(*founded(), declared)
    (rel,) = relations(events, state)
    assert rel.at_war
    assert rel.war_name == "War of Tests"
    assert rel.war_cause == "grudge"
    ended = make_event_with(
        K.WAR_ENDED, ("a", "b"), 5.0, {"outcome": "stalemate", "winner": None, "loser": None}
    )
    events, state = run(*founded(), declared, ended)
    (rel,) = relations(events, state)
    assert not rel.at_war
    assert rel.war_name is None
    assert rel.war_cause is None


def test_a_war_without_lore_has_no_name() -> None:
    events, state = run(*founded(), make_event(K.WAR_DECLARED, ("a", "b"), time=2))
    (rel,) = relations(events, state)
    assert rel.at_war
    assert rel.war_name is None


def test_wars_are_key_events() -> None:
    events, _ = run(*founded(), make_event(K.WAR_DECLARED, ("a", "b"), time=2))
    assert [e.kind for e in key_events(tuple(events), "b")] == [K.FOUNDING, K.WAR_DECLARED]
