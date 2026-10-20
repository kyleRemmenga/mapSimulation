"""War lore: causes, names, battles, and how they ride on events without deciding anything."""

import random
from itertools import pairwise

from pydantic import JsonValue

from mapsimulation import lore
from mapsimulation.model import Event, EventKind, People, SimParams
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


def busy_run(
    lore_seed: int | None = None, seed: int = 7, params: SimParams | None = None
) -> SimResult:
    peoples = tuple(
        make_people(f"p{i}", belligerence=0.4 + 0.1 * i, martial=0.4 + 0.1 * i) for i in range(5)
    )
    ctx = make_ctx(
        width=40, height=30, target=40, peoples=peoples, disasters=True, splits=True, params=params
    )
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
    # (even with the rules that read lore, kinship and faith, switched ON: the lore stream is pure
    # flavour, and the rolls that feed those rules come from the separate fate stream)
    one = busy_run(lore_seed=1).events
    two = busy_run(lore_seed=2).events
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


# ---- rulers: names and titles -----------------------------------------------------------------


def test_roman_numerals() -> None:
    assert [lore.roman(n) for n in (1, 4, 9, 14, 40, 90, 400, 1994, 3999)] == [
        "I", "IV", "IX", "XIV", "XL", "XC", "CD", "MCMXCIV", "MMMCMXCIX",
    ]  # fmt: skip
    assert lore.roman(0) == "0"
    assert lore.roman(4000) == "4000"


def test_a_peoples_names_sound_like_it_and_not_like_others() -> None:
    def names(pid: str) -> set[str]:
        rng = random.Random(0)
        taken: dict[str, int] = {}
        return {lore.figure_name(rng, pid, taken)[0] for _ in range(200)}

    a, b = names("aldoria"), names("brannock")
    assert len(a) <= 4 * 3 * 4  # a small palette of sounds
    assert a != b
    assert names("aldoria") == a  # stable across calls (and runs: it is hashed, not hash())


def test_a_repeated_name_gets_the_next_regnal_number() -> None:
    rng = random.Random(3)
    taken: dict[str, int] = {}
    seen = [lore.figure_name(rng, "p", taken) for _ in range(300)]
    for name, number in seen:
        assert 1 <= number <= taken[name]
    firsts = [n for n, k in seen if k == 1]
    assert len(set(firsts)) == len(firsts)  # a name is "the first" only once
    assert any(k > 1 for _, k in seen)


def test_titles_carry_number_and_epithet_and_survive_junk() -> None:
    assert lore.figure_title({"name": "Doric"}) == "Doric"
    assert (
        lore.figure_title({"name": "Doric", "number": 1, "epithet": "the Bold"}) == "Doric the Bold"
    )
    assert (
        lore.figure_title({"name": "Doric", "number": 3, "epithet": "the Bold"})
        == "Doric III the Bold"
    )
    assert lore.figure_title({"name": "Doric", "number": True}) == "Doric"
    assert lore.figure_title({"name": "Doric", "epithet": 5}) == "Doric"
    assert lore.figure_title({"name": 7}) == ""
    assert lore.figure_title({}) == ""


def test_epithets_lean_on_the_peoples_strongest_trait() -> None:
    others = ("ambition", "seafaring", "sociability", "mercantilism", "honor", "cohesion")
    quiet = dict.fromkeys(others, 0.1)
    warlike = make_people("w", martial=1.0, belligerence=1.0, **quiet)
    pool = {e for a in ("martial", "belligerence") for e in lore._EPITHETS[a]}  # pyright: ignore[reportPrivateUsage]
    rng = random.Random(1)
    picks = [lore.epithet_for(rng, warlike) for _ in range(300)]
    assert sum(p in pool for p in picks) > 240


def test_commanders_are_cleaned() -> None:
    assert lore.clean_commander({"name": "X", "ruler": True, "figure": "f1"}) == {
        "name": "X",
        "ruler": True,
        "figure": "f1",
    }
    assert lore.clean_commander({"name": "X", "ruler": "yes"}) == {"name": "X", "ruler": False}
    assert lore.clean_commander({"name": 5}) is None
    assert lore.clean_commander("x") is None
    assert lore.clean_commander({"name": "X", "figure": 9}) == {"name": "X", "ruler": False}


# ---- rulers: folding events -------------------------------------------------------------------


def figure(e: Event) -> dict[str, JsonValue]:
    fig = e.payload["figure"]
    assert isinstance(fig, dict)
    return fig


def succession(pid: str, time: float, ident: str, name: str, reason: str = "heir") -> Event:
    return make_event_with(
        K.SUCCESSION, (pid,), time, {"figure": {"id": ident, "name": name}, "reason": reason}
    )


def test_rulers_of_lists_reigns_and_closes_each_when_the_next_begins() -> None:
    events = [
        succession("a", 0, "f1", "Doric", "founding"),
        succession("b", 3, "f9", "Other"),
        succession("a", 20, "f2", "Edda", "usurpation"),
    ]
    first, second = lore.rulers_of(events, "a")
    assert (first["title"], first["start"], first["end"], first["reason"]) == (
        "Doric",
        0,
        20,
        "founding",
    )
    assert (second["title"], second["start"], second["end"]) == ("Edda", 20, None)
    assert second["id"] == "f2"
    assert len(lore.rulers_of(events, "b")) == 1
    assert lore.rulers_of(events, "zzz") == []


def test_a_reign_ends_with_the_people() -> None:
    events = [
        succession("a", 0, "f1", "Doric", "founding"),
        make_event(K.EXTINCTION, ("a",), time=7),
    ]
    (only,) = lore.rulers_of(events, "a")
    assert only["end"] == 7


def test_rulers_of_skips_malformed_entries() -> None:
    junk = [
        make_event_with(K.SUCCESSION, ("a",), 1.0, {"figure": "nope", "reason": "heir"}),
        make_event_with(K.SUCCESSION, ("a",), 2.0, {"figure": {"name": ""}, "reason": "heir"}),
        make_event_with(
            K.SUCCESSION, ("a",), 3.0, {"figure": {"id": 4, "name": "Ok"}, "reason": "??"}
        ),
    ]
    (kept,) = lore.rulers_of(junk, "a")
    assert kept["title"] == "Ok"
    assert kept["id"] is None
    assert kept["reason"] is None


# ---- rulers: in a simulation ------------------------------------------------------------------


def test_every_living_people_has_a_ruler_and_every_born_people_was_crowned_at_birth() -> None:
    result = busy_run()
    events = result.events
    for pid, state in result.state.peoples.items():
        assert (pid in result.state.rulers) == state.alive
    births = {e.time: e.actors[1:] for e in events if e.kind in (K.SPLIT, K.COLLAPSE)}
    assert births, "the busy run should see peoples born from splits"
    crowned = {(e.time, e.actors[0]) for e in events if e.kind == K.SUCCESSION}
    for time, children in births.items():
        for child in children:
            assert (time, child) in crowned


def test_reigns_are_continuous_unique_and_within_bounds() -> None:
    events = busy_run().events
    successions = [e for e in events if e.kind == K.SUCCESSION]
    assert len(successions) > 20
    ids = [figure(e)["id"] for e in successions]
    assert len(set(ids)) == len(ids)
    by_people: dict[str, list[Event]] = {}
    for e in successions:
        by_people.setdefault(e.actors[0], []).append(e)
    for line in by_people.values():
        assert line[0].payload["reason"] in ("founding", "secession")
        titles = [lore.figure_title(figure(e)) for e in line]
        assert len(set(titles)) == len(titles)
        for before, after in pairwise(line):
            assert 20.0 <= after.time - before.time <= 60.0
            assert after.payload["predecessor"] == figure(before)["id"]
            assert after.payload["reason"] in ("heir", "usurpation")


def test_a_ruler_dies_out_with_their_people_and_no_dead_people_is_crowned() -> None:
    result = busy_run()
    dead = {e.actors[0]: e.time for e in result.events if e.kind == K.EXTINCTION}
    for e in result.events:
        if e.kind == K.SUCCESSION and e.actors[0] in dead:
            assert e.time <= dead[e.actors[0]]


def test_victorious_commanders_are_named_and_rulers_match_the_throne() -> None:
    events = busy_run().events
    ends = [e for e in events if e.kind == K.WAR_ENDED and e.payload.get("winner")]
    assert ends
    led_by_ruler = 0
    for e in ends:
        commander = e.payload.get("commander")
        assert isinstance(commander, dict)
        assert isinstance(commander["name"], str)
        assert commander["name"] in e.text
        if commander["ruler"]:
            led_by_ruler += 1
            reigning = [
                s
                for s in events
                if s.kind == K.SUCCESSION
                and s.actors[0] == e.payload["winner"]
                and s.time <= e.time
            ][-1]
            assert figure(reigning)["id"] == commander["figure"]
    assert 0 < led_by_ruler < len(ends)  # some led by the ruler, some by generals
    assert not any(
        "commander" in e.payload
        for e in events
        if e.kind == K.WAR_ENDED and not e.payload.get("winner")
    )


def test_a_resumed_run_does_not_reuse_figure_ids_or_regnal_numbers() -> None:
    from mapsimulation.sim.engine import _Engine  # pyright: ignore[reportPrivateUsage]

    ctx = make_ctx(width=30, height=10, target=40, peoples=(people("a"), people("b")))
    engine = _Engine(ctx, random.Random(1), 0.0, 10.0)
    past = [
        make_event_with(
            K.SUCCESSION,
            ("a",),
            1.0,
            {"figure": {"id": "fig00007", "name": "Doric", "number": 3}, "reason": "heir"},
        ),
    ]
    engine.resume(WorldState(ctx, 0.0), from_time=5.0, reserved_ids=set(), forced=[], past=past)
    assert "fig00007" in engine.figure_ids
    assert engine.figure_names["a"]["Doric"] == 3
    assert engine._next_figure_id() not in {"fig00007"}  # pyright: ignore[reportPrivateUsage]


def test_a_death_the_events_do_not_show_still_ends_reigns_and_wars() -> None:
    reign = [succession("a", 0, "f1", "Doric", "founding")]
    assert lore.rulers_of(reign, "a")[0]["end"] is None
    assert lore.rulers_of(reign, "a", death=9.0)[0]["end"] == 9.0
    events = [make_event(K.WAR_DECLARED, ("a", "b"), time=1, war_name="W")]
    (open_war,) = lore.wars_of(events, "a")
    assert open_war["ended"] is None
    (record,) = lore.wars_of(events, "a", {"b": 6.0})
    assert (record["ended"], record["outcome"], record["ended_by"]) == (6.0, "extinction", "b")
    (mine,) = lore.wars_of(events, "b", {"b": 6.0, "a": 8.0})
    assert mine["ended"] == 6.0  # whichever fell first ended it
    (alive,) = lore.wars_of(events, "a", {"zzz": 1.0})
    assert alive["ended"] is None


def test_a_resumed_run_reserves_pinned_rulers_before_they_take_the_throne() -> None:
    from mapsimulation.sim.engine import _Engine  # pyright: ignore[reportPrivateUsage]

    ctx = make_ctx(width=30, height=10, target=40, peoples=(people("a"), people("b")))
    engine = _Engine(ctx, random.Random(1), 0.0, 1.0)
    pinned = make_event_with(
        K.SUCCESSION,
        ("a",),
        900.0,  # far beyond the end of this run: it will be warned about, not applied
        {"figure": {"id": "fig00042", "name": "Doric", "number": 2}, "reason": "heir"},
    )
    engine.resume(WorldState(ctx, 0.0), from_time=0.0, reserved_ids=set(), forced=[pinned], past=[])
    assert "fig00042" in engine.figure_ids
    assert engine.figure_names["a"]["Doric"] == 2


def test_a_resumed_run_crowns_living_peoples_that_have_no_ruler() -> None:
    from mapsimulation.sim.engine import _Engine  # pyright: ignore[reportPrivateUsage]

    ctx = make_ctx(width=30, height=10, target=40, peoples=(people("a"), people("b")))
    state = WorldState(ctx, 0.0)
    for i, pid in enumerate("ab"):  # a history from before rulers existed
        state.apply(make_event(K.FOUNDING, (pid,), region=i, population=500))
    engine = _Engine(ctx, random.Random(1), 0.0, 200.0)
    result = engine.resume(state, from_time=0.0, reserved_ids=set(), forced=[], past=[])
    assert set(result.state.rulers) == {"a", "b"}
    first = [e for e in result.events if e.kind == K.SUCCESSION and e.time == 0.0]
    assert sorted(e.actors[0] for e in first) == ["a", "b"]
    assert len({e.payload["figure"]["id"] for e in result.events if e.kind == K.SUCCESSION}) == len(  # type: ignore[index]
        [e for e in result.events if e.kind == K.SUCCESSION]
    )
    for pid in "ab":  # and the reigns go on from there
        assert len([e for e in result.events if e.kind == K.SUCCESSION and e.actors[0] == pid]) > 2


# ---- treaties ---------------------------------------------------------------------------------


def test_treaty_names_follow_the_outcome_and_the_battle_and_never_repeat() -> None:
    taken: set[str] = set()
    rng = random.Random(1)
    truce = lore.treaty_name(rng, "stalemate", None, taken)
    assert "Truce" in truce or "Accord" in truce
    peace = lore.treaty_name(rng, "attacker_victory", "the Battle of the Red Ford", taken)
    assert peace == "the Peace of the Red Ford"
    again = lore.treaty_name(rng, "defender_victory", "the Battle of the Red Ford", taken)
    assert again == "the Second Peace of the Red Ford"
    stock = lore.treaty_name(rng, "attacker_victory", None, taken)
    assert stock.startswith("the ")
    assert "Peace" in stock
    assert len(taken) == 4


def test_every_ended_war_in_a_history_is_sealed_by_its_own_treaty() -> None:
    from test_places import busy_run

    names: list[str] = []
    for seed in range(1, 5):
        seen: set[str] = set()
        for e in busy_run(seed).events:
            if e.kind != EventKind.WAR_ENDED:
                continue
            treaty = e.payload["treaty"]
            assert isinstance(treaty, str)
            assert treaty not in seen
            assert treaty in e.text
            seen.add(treaty)
            names.append(treaty)
    assert names


def test_wars_of_carries_the_treaty_and_tolerates_its_absence() -> None:
    ended = make_event_with(
        EventKind.WAR_ENDED,
        ("a", "b"),
        5.0,
        {"outcome": "stalemate", "winner": None, "treaty": "the Grey Truce"},
    )
    declared = make_event_with(EventKind.WAR_DECLARED, ("a", "b"), 1.0, {})
    (war,) = lore.wars_of([declared, ended], "a")
    assert war["treaty"] == "the Grey Truce"
    bare = make_event_with(EventKind.WAR_ENDED, ("a", "b"), 5.0, {"outcome": "stalemate"})
    (plain,) = lore.wars_of([declared, bare], "a")
    assert "treaty" not in plain


# ---- eras and legends -------------------------------------------------------------------------


def great(
    kind: EventKind, time: float, eid: str, actors: tuple[str, ...] = ("a",), **payload: JsonValue
) -> Event:
    event = make_event_with(kind, actors, time, dict(payload))
    return Event(
        id=eid, time=event.time, kind=event.kind, actors=event.actors, region=3, text="",
        payload=event.payload,
    )  # fmt: skip


def test_a_quiet_history_is_one_dawn_age() -> None:
    ages = lore.eras_of([], 0.0, 500.0)
    assert [a["name"] for a in ages] == ["the Dawn Age"]
    assert ages[0]["start"] == 0.0
    assert ages[0]["end"] == 500.0
    assert ages[0]["legend"] is None


def test_great_events_open_named_ages_with_legends_and_placeholders() -> None:
    events = [
        great(EventKind.DISASTER, 100.0, "e1", (), type="meteor"),
        great(EventKind.EXTINCTION, 300.0, "e2", ("b",)),
        great(EventKind.DISASTER, 310.0, "e3", (), type="meteor"),  # too soon after e2
        great(EventKind.DISASTER, 400.0, "e4", (), type="volcano"),  # not great
    ]
    ages = lore.eras_of(events, 0.0, 500.0)
    assert len(ages) == 3
    assert [a["start"] for a in ages] == [0.0, 100.0, 300.0]
    assert [a["end"] for a in ages] == [100.0, 300.0, 500.0]
    assert ages[1]["kind"] == "meteor"
    assert "{region:3}" in str(ages[1]["legend"])
    assert ages[2]["kind"] == "extinction"
    assert "{people:b}" in str(ages[2]["legend"])
    assert ages[1]["event"] == "e1"


def test_a_big_war_opens_an_age_named_for_it_but_a_small_one_does_not() -> None:
    big = great(
        EventKind.WAR_ENDED, 200.0, "w1", ("a", "b"),
        war_name="War of Ashes", winner="a", regions_taken=[1, 2, 3],
    )  # fmt: skip
    small = great(
        EventKind.WAR_ENDED, 400.0, "w2", ("a", "b"),
        war_name="War of Ice", winner="a", regions_taken=[1],
    )  # fmt: skip
    ages = lore.eras_of([big, small], 0.0, 600.0)
    assert [a["name"] for a in ages] == ["the Dawn Age", "the Age after the War of Ashes"]


def test_repeated_ages_get_an_ordinal_and_the_list_is_capped_and_deterministic() -> None:
    events = [
        great(EventKind.DISASTER, 100.0 * i, f"m{i}", (), type="meteor") for i in range(1, 40)
    ]
    first = lore.eras_of(events, 0.0, 5000.0)
    assert first == lore.eras_of(events, 0.0, 5000.0)
    assert len(first) == lore.MAX_ERAS
    names = [str(a["name"]) for a in first]
    assert len(set(names)) == len(names), "no two ages share a name"


def test_eras_ignore_events_that_are_not_well_formed() -> None:
    odd = [
        great(
            EventKind.WAR_ENDED,
            200.0,
            "x1",
            ("a", "b"),
            war_name=5,
            winner="a",
            regions_taken=[1, 2, 3],
        ),
        great(
            EventKind.WAR_ENDED,
            210.0,
            "x2",
            ("a", "b"),
            war_name="W",
            winner=None,
            regions_taken="no",
        ),
        great(EventKind.COLLAPSE, 220.0, "x3", ()),
    ]
    assert [a["name"] for a in lore.eras_of(odd, 0.0, 500.0)] == ["the Dawn Age"]


# ---- epithets and myths -----------------------------------------------------------------------


def tale_war(
    start: float, winner: str | None, taken: int, *, commander: bool = True, tag: str = "x"
) -> list[Event]:
    payload: dict[str, JsonValue] = {
        "outcome": "attacker_victory" if winner == "a" else "defender_victory",
        "winner": winner,
        "regions_taken": list(range(taken)),
        "war_name": f"War of {tag}",
    }
    if commander:
        payload["commander"] = {"name": "Hadrik", "ruler": True}
        payload["battle"] = {"name": f"the Battle of {tag}", "region": 1}
    declared = great(EventKind.WAR_DECLARED, start, f"d{tag}", ("a", "b"), war_name=f"War of {tag}")
    ended = great(EventKind.WAR_ENDED, start + 5, f"n{tag}", ("a", "b"), **payload)
    return [declared, ended]


def test_a_people_with_no_notable_past_has_no_epithet() -> None:
    assert lore.epithet_of([], "a") is None
    assert lore.epithet_of(tale_war(10, "a", 1), "a") is None


def test_epithets_follow_the_record_in_a_fixed_order_and_are_stable() -> None:
    wins = [e for i in range(3) for e in tale_war(10.0 * i, "a", 1, tag=str(i))]
    unbroken = lore.epithet_of(wins, "a")
    assert unbroken is not None
    assert unbroken["epithet"] in ("the Unbroken", "the Undefeated", "the Unyielding")
    assert "3 wars" in unbroken["because"]
    assert lore.epithet_of(wins, "a") == unbroken, "the same record gives the same epithet"
    beaten = lore.epithet_of([*wins, *tale_war(50, "b", 0, tag="9")], "a")
    assert beaten is not None
    assert beaten["epithet"] in ("the Victorious", "the Triumphant", "the Iron-Handed")
    losing = [e for i in range(3) for e in tale_war(10.0 * i, "b", 0, tag=f"L{i}")]
    embattled = lore.epithet_of(losing, "a")
    assert embattled is not None
    assert "lost 3 wars" in embattled["because"]
    gone = lore.epithet_of(wins, "a", death=100.0)
    assert gone is not None
    assert gone["epithet"] in ("the Vanished", "the Lost", "the Last Remembered")


def test_voyages_and_alliances_earn_epithets_too() -> None:
    sea = [great(EventKind.EXPANSION, 10.0 * i, f"s{i}", ("a",), by_sea=True) for i in range(3)]
    found = lore.epithet_of(sea, "a")
    assert found is not None
    assert "3 shores" in found["because"]
    treaties = [great(EventKind.ALLIANCE, 10.0 * i, f"t{i}", ("a", "b")) for i in range(4)]
    sworn = lore.epithet_of(treaties, "a")
    assert sworn is not None
    assert "4 alliances" in sworn["because"]


def test_myths_come_from_the_biggest_named_victories_and_carry_a_people_placeholder() -> None:
    events = [
        *tale_war(10, "a", 1, tag="small"),
        *tale_war(100, "a", 5, tag="big"),
        *tale_war(200, "a", 3, commander=False, tag="nameless"),
        *tale_war(300, "b", 4, tag="lost"),
    ]
    tales = lore.myths_of(events, "a")
    assert [t["war"] for t in tales] == ["War of big", "War of small"]
    assert "{people:a}" in str(tales[0]["text"])
    assert "Hadrik" in str(tales[0]["text"])
    assert "Battle of big" in str(tales[0]["text"])
    assert len(lore.myths_of(events, "a", limit=1)) == 1
    assert lore.myths_of([], "a") == []


def test_a_name_containing_a_template_word_is_not_substituted_twice() -> None:
    declared, ended = tale_war(100, "a", 3, tag="x")
    odd: dict[str, JsonValue] = {
        "war_name": "{war}",
        "commander": {"name": "{battle} {people}", "ruler": True},
    }
    events = [
        Event(
            id=e.id, time=e.time, kind=e.kind, actors=e.actors, region=3, text="",
            payload={**e.payload, **odd},
        )
        for e in (declared, ended)
    ]  # fmt: skip
    (tale,) = lore.myths_of(events, "a")
    assert "{battle} {people}" in str(tale["text"]), "the commander's name is kept as written"
    assert str(tale["text"]).count("{people:a}") <= 1
