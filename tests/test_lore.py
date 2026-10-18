"""War lore: causes, names, battles, and how they ride on events without deciding anything."""

import random

from mapsimulation import lore
from mapsimulation.model import Event, EventKind, People
from mapsimulation.sim.engine import SimResult, simulate
from mapsimulation.sim.setup import assign_homes
from mapsimulation.sim.state import WorldState
from sim_helpers import make_ctx, make_event, make_event_with, make_people
from test_sim_hardening import decisions_digest, digest

K = EventKind


def cause(who: People, defender: str, past: list[Event], *, by_sea: bool = False) -> str:
    return lore.war_cause(who, defender, reversed(past), by_sea=by_sea)  # (history is newest first)


def people(pid: str = "a", **traits: float):
    return make_people(pid, **{"belligerence": 0.3, "ambition": 0.3, **traits})


# ---- cause -----------------------------------------------------------------------------------


def test_a_betrayal_by_the_defender_is_the_cause() -> None:
    past = [make_event(K.TREATY_BROKEN, ("b", "a"), time=1, reason="betrayal")]
    assert cause(people("a"), "b", past, by_sea=False) == "betrayal"


def test_betraying_the_defender_oneself_gives_no_such_grievance() -> None:
    past = [make_event(K.TREATY_BROKEN, ("a", "b"), time=1, reason="betrayal")]
    assert cause(people("a"), "b", past, by_sea=False) == "border"


def test_losing_the_last_war_makes_a_grudge_and_winning_it_does_not() -> None:
    def ended(loser: str, winner: str) -> Event:
        return make_event_with(
            K.WAR_ENDED, ("a", "b"), 2.0, {"outcome": "x", "winner": winner, "loser": loser}
        )

    assert cause(people("a"), "b", [ended("a", "b")]) == "grudge"
    assert cause(people("a"), "b", [ended("b", "a")]) == "border"


def test_only_the_most_recent_war_counts_for_a_grudge() -> None:
    lost = make_event_with(K.WAR_ENDED, ("a", "b"), 2.0, {"loser": "a", "winner": "b"})
    won = make_event_with(K.WAR_ENDED, ("a", "b"), 5.0, {"loser": "b", "winner": "a"})
    assert cause(people("a"), "b", [lost, won]) == "border"


def test_temperament_and_sea_decide_when_there_is_no_history() -> None:
    assert cause(people(), "b", [], by_sea=True) == "sea_rivalry"
    assert cause(people(belligerence=0.9), "b", [], by_sea=False) == "glory"
    assert cause(people(ambition=0.9), "b", [], by_sea=False) == "conquest"
    assert cause(people(), "b", [], by_sea=False) == "border"


def test_unrelated_peoples_past_is_ignored() -> None:
    past = [make_event(K.TREATY_BROKEN, ("c", "a"), time=1, reason="betrayal")]
    assert cause(people("a"), "b", past, by_sea=False) == "border"


# ---- names -----------------------------------------------------------------------------------


def test_every_cause_has_a_phrase_and_a_pool_of_names() -> None:
    for c in lore.CAUSES:
        assert lore.CAUSE_PHRASES[c]
        assert lore.war_name(random.Random(1), c, set())


def test_a_repeated_name_gets_an_ordinal_so_names_are_unique() -> None:
    taken: set[str] = set()
    rng = random.Random(0)
    names = [lore.war_name(rng, "ally_call", taken) for _ in range(12)]  # only 3 base names
    assert len(set(names)) == len(names)
    assert any(n.startswith("Second ") for n in names)


def test_names_are_deterministic_for_a_seed() -> None:
    def run() -> list[str]:
        rng = random.Random("lore")
        taken: set[str] = set()
        return [lore.war_name(rng, "border", taken) for _ in range(5)]

    assert run() == run()


def test_battles_have_names() -> None:
    assert lore.battle_name(random.Random(3)).startswith("the ")


# ---- the engine ------------------------------------------------------------------------------


def busy_run(lore_seed: int | None = None, seed: int = 7) -> SimResult:
    peoples = tuple(
        make_people(f"p{i}", belligerence=0.4 + 0.1 * i, martial=0.4 + 0.1 * i) for i in range(5)
    )
    ctx = make_ctx(width=40, height=30, target=40, peoples=peoples, disasters=True, splits=True)
    homes = assign_homes(peoples, ctx, random.Random(seed))
    return simulate(
        ctx,
        homes,
        rng=random.Random(seed),
        start=0.0,
        end=1500.0,
        lore_rng=None if lore_seed is None else random.Random(lore_seed),
    )


def test_every_simulated_war_is_named_and_has_a_cause() -> None:
    events = busy_run().events
    declared = [e for e in events if e.kind == K.WAR_DECLARED]
    assert len(declared) >= 3
    for e in declared:
        assert isinstance(e.payload.get("war_name"), str)
        assert e.payload.get("cause") in lore.CAUSES
        assert str(e.payload["war_name"]) in e.text


def test_interventions_share_the_name_of_the_war_they_join() -> None:
    events = busy_run().events
    declared = [e for e in events if e.kind == K.WAR_DECLARED]
    joins = [e for e in declared if e.payload.get("intervention")]
    assert joins, "the reference run should see allies join wars"
    for join in joins:
        principal = join.payload["on_behalf_of"]
        original = next(
            e
            for e in declared
            if not e.payload.get("intervention") and e.time == join.time and principal in e.actors
        )
        assert join.payload["war_name"] == original.payload["war_name"]
        assert join.payload["cause"] == "ally_call"


def test_a_civil_war_is_named_and_its_end_repeats_the_name() -> None:
    for seed in range(1, 30):
        events = busy_run(seed=seed).events
        civil = [e for e in events if e.kind == K.SPLIT and e.payload["cause"] == "civil_war"]
        if not civil:
            continue
        split = civil[0]
        assert isinstance(split.payload.get("war_name"), str)
        end = next(
            e for e in events if e.kind == K.WAR_ENDED and set(e.actors) == set(split.actors)
        )
        assert end.payload["war_name"] == split.payload["war_name"]
        return
    raise AssertionError("no civil war in 30 seeds")


def test_decisive_wars_name_a_battle_in_a_sensible_region() -> None:
    events = busy_run().events
    ends = [e for e in events if e.kind == K.WAR_ENDED and e.payload.get("winner")]
    battles = [e.payload["battle"] for e in ends if "battle" in e.payload]
    assert battles
    for battle in battles:
        assert isinstance(battle, dict)
        assert isinstance(battle["name"], str)
        assert isinstance(battle["region"], int)
    taken = [e for e in ends if e.payload["regions_taken"]]
    for e in taken:
        assert e.payload["battle"]["region"] in e.payload["regions_taken"]  # type: ignore[index]


def test_a_different_lore_stream_changes_the_story_but_never_the_decisions() -> None:
    one, two = busy_run(lore_seed=1).events, busy_run(lore_seed=2).events
    assert decisions_digest(one) == decisions_digest(two)
    assert digest(one) != digest(two)
    assert [e.text for e in one] != [e.text for e in two]


def test_the_default_lore_stream_is_fixed() -> None:
    assert digest(busy_run().events) == digest(busy_run().events)


# ---- the reducer ----------------------------------------------------------------------------


def test_the_reducer_keeps_a_wars_name_and_ignores_nonsense() -> None:
    peoples = tuple(make_people(pid) for pid in "abc")
    state = WorldState(make_ctx(width=30, height=10, target=40, peoples=peoples), 0.0)
    for i, pid in enumerate("abc"):
        state.apply(make_event(K.FOUNDING, (pid,), region=i, population=500))
    state.apply(make_event(K.WAR_DECLARED, ("a", "b"), time=1, war_name="War of Tests"))
    state.apply(make_event(K.WAR_DECLARED, ("a", "c"), time=1, war_name="x" * 500))
    (named,) = [w for w in state.wars.values() if w.defender == "b"]
    (huge,) = [w for w in state.wars.values() if w.defender == "c"]
    assert named.name == "War of Tests"
    assert huge.name is None


# ---- folding a people's wars -----------------------------------------------------------------


def test_wars_of_folds_declarations_and_endings_into_records() -> None:
    events = [
        make_event(K.WAR_DECLARED, ("a", "b"), time=1, war_name="War of Tests", cause="grudge"),
        make_event_with(
            K.WAR_ENDED,
            ("a", "b"),
            4.0,
            {
                "outcome": "attacker_victory",
                "winner": "a",
                "loser": "b",
                "regions_taken": [3, 4],
                "battle": {"name": "the Battle of X", "region": 3},
            },
        ),
        make_event(K.WAR_DECLARED, ("c", "a"), time=6),  # a DM war: no lore at all
    ]
    mine = lore.wars_of(events, "a")
    first, second = mine
    assert first["name"] == "War of Tests"
    assert first["cause_text"] == lore.CAUSE_PHRASES["grudge"]
    assert (first["started"], first["ended"], first["against"]) == (1, 4.0, "b")
    assert first["outcome"] == "attacker_victory"
    assert first["regions_taken"] == 2
    assert first["battle"] == {"name": "the Battle of X", "region": 3}
    assert second["ended"] is None
    assert second["against"] == "c"
    assert "name" not in second
    assert [r["against"] for r in lore.wars_of(events, "b")] == ["a"]


def test_wars_of_treats_a_civil_war_split_as_a_war_the_rebels_began() -> None:
    split = make_event(
        K.SPLIT, ("parent", "rebels"), time=2, cause="civil_war", war_name="Brothers' War"
    )
    (record,) = lore.wars_of([split], "parent")
    assert record["civil_war"] is True
    assert record["aggressor"] == "rebels"
    assert record["cause"] == "secession"
    assert record["name"] == "Brothers' War"
    assert lore.wars_of([make_event(K.SPLIT, ("p", "c"), cause="secession")], "p") == []


def test_wars_of_survives_an_ending_without_a_declaration() -> None:
    end = make_event_with(K.WAR_ENDED, ("a", "b"), 3.0, {"outcome": "stalemate", "war_name": "N"})
    (record,) = lore.wars_of([end], "b")
    assert record["started"] is None
    assert record["name"] == "N"
    assert record["ended"] == 3.0


# ---- hostile or odd lore (DM edits, old projects) ---------------------------------------------


def test_lore_readers_drop_values_that_are_not_sensible_names() -> None:
    assert lore.clean_name("War of Tests") == "War of Tests"
    for bad in (None, 5, "", "x" * 500, {"a": 1}, ["x"], True):
        assert lore.clean_name(bad) is None
    assert lore.clean_battle({"name": "the Battle of X", "region": 4}) == {
        "name": "the Battle of X",
        "region": 4,
    }
    assert lore.clean_battle({"name": "the Battle of X", "region": True}) == {
        "name": "the Battle of X"
    }
    assert lore.clean_battle({"name": 5}) is None
    assert lore.clean_battle({"name": "y" * 999}) is None
    assert lore.clean_battle("nope") is None


def test_wars_of_never_passes_junk_lore_to_the_client() -> None:
    declared = make_event(K.WAR_DECLARED, ("a", "b"), time=1, war_name=7, cause=["x"])
    ended = make_event_with(
        K.WAR_ENDED,
        ("a", "b"),
        2.0,
        {"outcome": "stalemate", "war_name": "n" * 999, "battle": {"name": {"x": 1}}},
    )
    (record,) = lore.wars_of([declared, ended], "a")
    assert "name" not in record
    assert "cause" not in record
    assert "battle" not in record


# ---- sequences of wars ------------------------------------------------------------------------


def war_pair(start: float, end: float, name: str) -> list[Event]:
    return [
        make_event(K.WAR_DECLARED, ("a", "b"), time=start, war_name=name),
        make_event_with(K.WAR_ENDED, ("a", "b"), end, {"outcome": "stalemate"}),
    ]


def test_two_wars_between_the_same_pair_are_separate_records() -> None:
    events = [*war_pair(1, 2, "First"), *war_pair(5, 6, "Second")]
    first, second = lore.wars_of(events, "a")
    assert (first["name"], first["ended"]) == ("First", 2.0)
    assert (second["name"], second["ended"]) == ("Second", 6.0)


def test_an_intervention_is_closed_by_its_own_pairwise_ending() -> None:
    events = [
        make_event(K.WAR_DECLARED, ("a", "b"), time=1, war_name="W"),
        make_event(K.WAR_DECLARED, ("c", "b"), time=1, war_name="W", intervention=True),
        make_event_with(K.WAR_ENDED, ("a", "b"), 3.0, {"outcome": "stalemate"}),
    ]
    (mine,) = lore.wars_of(events, "c")
    assert mine["intervention"] is True
    assert mine["ended"] is None  # its own war goes on until its own war_ended
    (theirs,) = lore.wars_of(events, "a")
    assert theirs["ended"] == 3.0


def test_a_war_ends_when_either_combatant_dies_out() -> None:
    events = [
        make_event(K.WAR_DECLARED, ("a", "b"), time=1, war_name="W"),
        make_event(K.EXTINCTION, ("b",), time=4),
    ]
    for who in ("a", "b"):
        (record,) = lore.wars_of(events, who)
        assert record["ended"] == 4
        assert record["outcome"] == "extinction"
        assert record["ended_by"] == "b"
    unrelated = [*events, make_event(K.EXTINCTION, ("z",), time=5)]
    assert lore.wars_of(unrelated, "a")[0]["ended"] == 4


# ---- resuming a history -----------------------------------------------------------------------


def test_a_resumed_run_remembers_the_names_and_the_past_it_continues() -> None:
    from mapsimulation.sim.engine import _Engine  # pyright: ignore[reportPrivateUsage]

    ctx = make_ctx(width=30, height=10, target=40, peoples=(people("a"), people("b")))
    engine = _Engine(ctx, random.Random(1), 0.0, 10.0)
    past = [
        make_event(K.WAR_DECLARED, ("a", "b"), time=1, war_name="Border War"),
        make_event(K.WAR_DECLARED, ("c", "b"), time=1, war_name="Ally War", intervention=True),
        make_event(K.SPLIT, ("a", "r"), time=2, cause="civil_war", war_name="Brothers' War"),
        make_event(K.SPLIT, ("a", "s"), time=3, cause="secession", war_name="Not A War"),
    ]
    engine.resume(WorldState(ctx, 0.0), from_time=5.0, reserved_ids=set(), forced=[], past=past)
    assert engine.war_names == {"Border War", "Brothers' War"}  # wars, not their allies' copies
    fresh = lore.war_name(random.Random(0), "border", {"Border War"})
    assert fresh != "Border War"
    newer = make_event(K.NOTE, (), time=6)
    assert list(engine._recent())[-len(past) :] == list(reversed(past))  # pyright: ignore[reportPrivateUsage]
    engine.events.append(newer)
    assert next(iter(engine._recent())) is newer  # pyright: ignore[reportPrivateUsage]
