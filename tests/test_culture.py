"""Cultures: the culture event, kinship, lineage-based name palettes, and their light effect."""

import random
from dataclasses import replace

import pytest
from pydantic import JsonValue

from cartulary import lore
from cartulary.edit import insert_event
from cartulary.model import Event, EventKind, SimParams
from cartulary.sim.engine import SimResult, _Engine, simulate  # pyright: ignore[reportPrivateUsage]
from cartulary.sim.setup import assign_homes
from cartulary.sim.state import InvalidEventError, SimContext, WorldState
from sim_helpers import make_ctx, make_event, make_event_with, make_people
from test_edit import assert_consistent, busy, dm_event, living_at
from test_sim_hardening import decisions_digest, digest

K = EventKind


def founded(*pids_: str, params: SimParams | None = None) -> WorldState:
    ctx = make_ctx(
        width=30,
        height=10,
        target=30,
        peoples=tuple(make_people(p) for p in "abcd"),
        params=params,
    )
    state = WorldState(ctx, 0.0)
    for i, pid in enumerate(pids_ or "abcd"):
        state.apply(make_event(K.FOUNDING, (pid,), region=i, population=100))
    return state


def culture(
    pid: str,
    ident: str,
    reason: str = "founding",
    *,
    name: str | None = None,
    parent: str | None = None,
    time: float = 0.5,
) -> Event:
    body: dict[str, object] = {"id": ident}
    if name is not None or parent is not None or reason in ("founding", "drift"):
        body["name"] = name or ident.title()
    if parent is not None:
        body["parent"] = parent
    return make_event_with(K.CULTURE, (pid,), time, {"culture": body, "reason": reason})


def body(e: Event) -> dict[str, JsonValue]:
    """The culture object in a culture event's payload."""
    found = e.payload["culture"]
    assert isinstance(found, dict)
    return found


def join(pid: str, ident: str, reason: str = "birth", time: float = 0.5) -> Event:
    return make_event_with(K.CULTURE, (pid,), time, {"culture": {"id": ident}, "reason": reason})


# ---- the reducer ------------------------------------------------------------------------------


def test_a_new_culture_id_defines_it_and_a_known_one_joins_it() -> None:
    state = founded()
    state.apply(
        make_event_with(
            K.CULTURE,
            ("a",),
            1.0,
            {
                "culture": {"id": "c1", "name": "Aldori", "customs": ["burial in barrows"]},
                "reason": "founding",
            },
        )
    )
    state.apply(join("b", "c1", time=1.5))
    assert state.culture_of == {"a": "c1", "b": "c1"}
    defined = state.cultures["c1"]
    assert (defined.name, defined.parent, defined.customs) == (
        "Aldori",
        None,
        ("burial in barrows",),
    )
    state.apply(culture("b", "c2", "drift", name="Noraldori", parent="c1", time=2.0))
    assert state.culture_of["b"] == "c2"
    assert state.cultures["c2"].parent == "c1"
    assert state.culture_of["a"] == "c1"  # a is not moved by b's drift


@pytest.mark.parametrize(
    "bad",
    [
        {"culture": None, "reason": "founding"},
        {"culture": {"id": "c1", "name": "X"}, "reason": "??"},
        {"culture": {"id": "c1", "name": "X"}},
        {"culture": {"id": "bad id", "name": "X"}, "reason": "founding"},
        {"culture": {"id": 5, "name": "X"}, "reason": "founding"},
        {"culture": {"id": "c1"}, "reason": "founding"},  # unknown and unnamed
        {"culture": {"id": "c1", "name": ""}, "reason": "founding"},
        {"culture": {"id": "c1", "name": "N" * 500}, "reason": "founding"},
        {"culture": {"id": "c1", "name": "X", "parent": "nope"}, "reason": "drift"},
        {"culture": {"id": "c1", "name": "X", "parent": []}, "reason": "drift"},
        {"culture": {"id": "c1", "name": "X", "parent": {}}, "reason": "drift"},
        {"culture": {"id": "c1", "name": "X", "parent": 5}, "reason": "drift"},
        {"culture": {"id": "c1", "name": "X", "customs": "not a list"}, "reason": "founding"},
        {"culture": {"id": "c1", "name": "X", "customs": [5]}, "reason": "founding"},
        {"culture": {"id": "c1", "name": "X", "customs": ["x"] * 9}, "reason": "founding"},
        {"culture": {"id": "c1", "name": "X", "customs": ["y" * 500]}, "reason": "founding"},
    ],
)
def test_a_malformed_culture_event_is_rejected_and_changes_nothing(bad: dict[str, object]) -> None:
    state = founded()
    before = state.snapshot()
    with pytest.raises(InvalidEventError):
        state.apply(make_event_with(K.CULTURE, ("a",), 1.0, bad))
    assert state.snapshot() == before
    assert state.cultures == {}
    assert state.culture_of == {}


def test_only_a_living_people_can_have_a_culture_and_death_clears_it() -> None:
    state = founded()
    with pytest.raises(InvalidEventError, match="not a living people"):
        state.apply(culture("zzz", "c1"))
    state.apply(culture("a", "c1"))
    state.apply(make_event(K.EXTINCTION, ("a",), time=2.0))
    assert "a" not in state.culture_of
    assert "c1" in state.cultures  # the culture itself is history, and stays defined
    with pytest.raises(InvalidEventError):
        state.apply(join("a", "c1", time=3.0))


def test_a_culture_event_names_exactly_one_people() -> None:
    state = founded()
    event = make_event_with(
        K.CULTURE, ("a", "b"), 1.0, {"culture": {"id": "c", "name": "X"}, "reason": "founding"}
    )
    with pytest.raises(InvalidEventError):
        state.apply(event)


def test_culture_state_is_copied_and_shows_in_snapshots() -> None:
    state = founded()
    state.apply(culture("a", "c1"))
    clone = state.copy()
    clone.apply(culture("b", "c2"))
    assert "b" not in state.culture_of
    assert "c2" not in state.cultures
    assert clone.snapshot() != state.snapshot()
    again = founded()
    again.apply(culture("a", "c1"))
    assert again.snapshot() == state.snapshot()


# ---- kinship ----------------------------------------------------------------------------------


def kin_world() -> WorldState:
    state = founded()
    state.apply(culture("a", "ca"))
    state.apply(join("b", "ca"))
    state.apply(culture("c", "cc", "drift", parent="ca"))
    state.apply(culture("d", "cd"))
    return state


def test_kinship_is_one_for_the_same_culture_half_for_relatives_and_zero_for_strangers() -> None:
    state = kin_world()
    assert state.kinship("a", "b") == 1.0
    assert state.kinship("a", "c") == 0.5
    assert state.kinship("c", "a") == 0.5
    assert state.kinship("a", "d") == 0.0
    assert state.kinship("c", "d") == 0.0


def test_kinship_runs_through_a_shared_ancestor_not_just_a_parent() -> None:
    state = kin_world()
    state.apply(culture("c", "cc2", "drift", parent="cc"))  # c is now a grandchild of ca
    state.apply(culture("d", "dd", "drift", parent="ca", time=0.6))  # d is another descendant
    assert state.lineage("cc2") == ["ca", "cc", "cc2"]
    assert state.kinship("c", "d") == 0.5  # cousins: they share the ancestor ca
    assert state.kinship("c", "a") == 0.5  # a descendant and its root


def test_kinship_is_zero_when_a_people_has_no_culture() -> None:
    state = founded()
    state.apply(culture("a", "ca"))
    assert state.kinship("a", "b") == 0.0
    assert state.kinship("b", "c") == 0.0


# ---- generators -------------------------------------------------------------------------------


def test_culture_and_drift_names_are_unique_and_deterministic() -> None:
    def names() -> list[str]:
        rng, taken = random.Random(5), set[str]()
        made = [lore.culture_name(rng, taken) for _ in range(40)]
        return [*made, lore.drift_name(rng, made[0], taken), lore.drift_name(rng, made[0], taken)]

    first = names()
    assert first == names()
    assert len(set(first)) == len(first)
    assert all(n[0].isupper() for n in first)


def test_a_drifted_name_contains_its_parents() -> None:
    name = lore.drift_name(random.Random(1), "Aldori", set())
    assert name.endswith("aldori")


def test_customs_keep_two_of_the_parents_and_never_repeat() -> None:
    rng = random.Random(2)
    fresh = lore.customs_for(rng)
    assert len(fresh) == 3
    assert len(set(fresh)) == 3
    drifted = lore.customs_for(rng, fresh)
    assert len(drifted) == 3
    assert len(set(drifted)) == 3
    assert len(set(drifted) & set(fresh)) >= 2


def test_related_cultures_sound_alike_and_unrelated_ones_do_not() -> None:
    def sounds(chain: list[str]) -> set[str]:
        onsets, middles, endings = lore._voice(chain)  # pyright: ignore[reportPrivateUsage]
        return {*onsets, *middles, *endings}

    parent = sounds(["root"])
    child = sounds(["root", "child"])
    stranger = sounds(["other"])
    assert len(parent & child) >= len(parent) - 2  # one onset and one ending swapped, at most
    assert len(parent & child) > len(parent & stranger)
    assert sounds(["root", "child"]) == child  # stable
    assert sounds(["root", "other-child"]) != child  # siblings differ from one another


def test_peoples_of_one_culture_name_their_rulers_alike() -> None:
    rng_a, rng_b = random.Random(1), random.Random(1)
    same_a = {lore.figure_name(rng_a, ["c1"], {})[0] for _ in range(60)}
    same_b = {lore.figure_name(rng_b, ["c1"], {})[0] for _ in range(60)}
    assert same_a == same_b  # a culture's palette, not a people's id, decides the sounds
    other = {lore.figure_name(random.Random(1), ["c2"], {})[0] for _ in range(60)}
    assert other != same_a


# ---- folding a people's cultural history ---------------------------------------------------------


def test_culture_history_follows_a_people_through_drifts_and_ends_with_its_death() -> None:
    events = [
        culture("a", "ca", name="Aldori", time=0.0),
        join("b", "ca", time=1.0),
        culture("b", "cb", "drift", name="Noraldori", parent="ca", time=30.0),
        join("c", "cb", time=40.0),
    ]
    first, second = lore.culture_history(events, "b")
    assert (first["name"], first["reason"], first["start"], first["end"]) == (
        "Aldori",
        "birth",
        1.0,
        30.0,
    )
    assert (second["name"], second["reason"], second["parent"]) == ("Noraldori", "drift", "ca")
    assert second["end"] is None
    assert lore.culture_history(events, "b", death=50.0)[-1]["end"] == 50.0
    (only,) = lore.culture_history(events, "c")
    assert only["name"] == "Noraldori"  # a culture that is only joined takes its defining name
    assert lore.culture_history(events, "zzz") == []


def test_culture_history_skips_malformed_events() -> None:
    junk = [
        make_event_with(K.CULTURE, ("a",), 1.0, {"culture": "nope", "reason": "founding"}),
        make_event_with(K.CULTURE, ("a",), 2.0, {"culture": {"id": 5}, "reason": "founding"}),
        make_event_with(
            K.CULTURE, ("a",), 3.0, {"culture": {"id": "x"}, "reason": "birth"}
        ),  # unknown
        culture("a", "ok", name="Fine", time=4.0),
    ]
    (kept,) = lore.culture_history(junk, "a")
    assert kept["name"] == "Fine"


# ---- the engine -------------------------------------------------------------------------------


def busy_run(seed: int = 7, params: SimParams | None = None, end: float = 1500.0) -> SimResult:
    peoples = tuple(
        make_people(f"p{i}", belligerence=0.4 + 0.1 * i, martial=0.4 + 0.1 * i) for i in range(5)
    )
    ctx = make_ctx(
        width=40, height=30, target=40, peoples=peoples, disasters=True, splits=True, params=params
    )
    homes = assign_homes(peoples, ctx, random.Random(seed))
    # (lore and fate streams per seed, as a real run has: the defaults are the same for every run)
    return simulate(
        ctx,
        homes,
        rng=random.Random(seed),
        start=0.0,
        end=end,
        lore_rng=random.Random(f"{seed}:lore"),
        fate_rng=random.Random(f"{seed}:fate"),
    )


def test_every_living_people_has_a_culture_and_every_birth_gives_one_at_once() -> None:
    result = busy_run()
    for pid, people in result.state.peoples.items():
        assert (pid in result.state.culture_of) == people.alive
    births = {
        (e.time, c) for e in result.events if e.kind in (K.SPLIT, K.COLLAPSE) for c in e.actors[1:]
    }
    assert births
    given = {(e.time, e.actors[0]) for e in result.events if e.kind == K.CULTURE}
    assert births <= given


def test_a_child_takes_its_parents_culture_or_drifts_from_exactly_that_one() -> None:
    checked = 0
    for seed in (7, 8, 9):  # one seed alone may hold only a few births
        events = busy_run(seed).events
        parent_of = {
            c: e.actors[0] for e in events if e.kind in (K.SPLIT, K.COLLAPSE) for c in e.actors[1:]
        }
        current: dict[str, str] = {}
        for e in events:
            if e.kind != K.CULTURE or e.region is not None:  # (a province's drift is not theirs)
                continue
            pid, reason, found = e.actors[0], e.payload["reason"], body(e)
            if pid in parent_of and reason in ("birth", "drift"):
                inherited = current[parent_of[pid]]
                assert (found["id"] if reason == "birth" else found["parent"]) == inherited
                checked += 1
            current[pid] = str(found["id"])
    assert checked > 3


def test_kinship_is_symmetric_and_a_people_is_its_own_kin() -> None:
    state = kin_world()
    for x in "abcd":
        assert state.kinship(x, x) == 1.0
        for y in "abcd":
            assert state.kinship(x, y) == state.kinship(y, x)


def test_a_long_drift_chain_stays_within_the_name_limit_and_replays() -> None:
    rng, taken = random.Random(3), set[str]()
    state = founded()
    state.apply(culture("a", "g0", name=lore.culture_name(rng, taken)))
    for n in range(1, 60):
        parent = state.cultures[f"g{n - 1}"]
        name = lore.drift_name(rng, parent.name, taken)
        assert 0 < len(name) <= lore.MAX_NAME
        state.apply(culture("a", f"g{n}", "drift", name=name, parent=f"g{n - 1}", time=float(n)))
    assert len(state.lineage("g59")) == 60  # the family tree survives even where names start over
    assert state.kinship("a", "a") == 1.0


def test_cultures_are_founded_inherited_or_drifted_with_unique_ids_and_names() -> None:
    events = busy_run(8).events  # (a seed whose run drifts at least once; drift is a chance)
    cultures = [e for e in events if e.kind == K.CULTURE]
    defining = [e for e in cultures if "name" in body(e)]
    ids = [body(e)["id"] for e in defining]
    names = [body(e)["name"] for e in defining]
    assert len(set(ids)) == len(ids)
    assert len(set(names)) == len(names)
    reasons = {str(e.payload["reason"]) for e in cultures}
    assert {"founding", "birth", "drift"} <= reasons
    founders = [e for e in cultures if e.payload["reason"] == "founding"]
    assert len({e.actors[0] for e in founders}) == len(founders)  # one each
    assert {e.time for e in founders} == {0.0}
    for e in cultures:
        if e.payload["reason"] == "drift":
            assert body(e)["parent"]
        if e.payload["reason"] == "birth":
            assert "name" not in body(e)  # (it joins a culture that exists)


def test_rebels_drift_into_new_cultures_more_often_than_secessionists() -> None:
    drifted = {"civil_war": 0, "secession": 0}
    total = {"civil_war": 0, "secession": 0}
    for seed in range(1, 40):
        events = busy_run(seed=seed).events
        by_child = {e.actors[1]: str(e.payload["cause"]) for e in events if e.kind == K.SPLIT}
        for e in events:
            if (
                e.kind == K.CULTURE
                and e.region is None
                and by_child.get(e.actors[0]) in total
                and e.payload["reason"] in ("drift", "birth")
            ):
                total[by_child[e.actors[0]]] += 1
                drifted[by_child[e.actors[0]]] += e.payload["reason"] == "drift"
    assert total["civil_war"] > 20
    assert total["secession"] > 20
    assert drifted["civil_war"] / total["civil_war"] > drifted["secession"] / total["secession"]


def test_a_resumed_run_backfills_cultures_and_remembers_what_the_past_defined() -> None:
    ctx = make_ctx(width=30, height=10, target=40, peoples=(make_people("a"), make_people("b")))
    state = WorldState(ctx, 0.0)
    for i, pid in enumerate("ab"):  # a history from before cultures existed
        state.apply(make_event(K.FOUNDING, (pid,), region=i, population=500))
    engine = _Engine(ctx, random.Random(1), 0.0, 100.0)
    past = [culture("z", "cul0007", name="Taken", time=0.0)]
    result = engine.resume(state, from_time=0.0, reserved_ids=set(), forced=[], past=past)
    assert set(result.state.culture_of) == {"a", "b"}
    assert "cul0007" in engine.culture_ids
    assert "Taken" in engine.culture_names
    made = [body(e) for e in result.events if e.kind == K.CULTURE]
    assert "Taken" not in [c.get("name") for c in made]
    assert "cul0007" not in [c["id"] for c in made]


# ---- the light effect -------------------------------------------------------------------------


def hub_world(affinity: float) -> tuple[SimContext, int, list[int]]:
    peoples = tuple(make_people(p, sociability=1.0, mercantilism=1.0, honor=1.0) for p in "abcd")
    ctx = make_ctx(
        width=30,
        height=10,
        target=30,
        peoples=peoples,
        params=SimParams(alliance_chance=1.0, trade_chance=1.0, culture_affinity=affinity),
    )
    hub = next(r for r in range(len(ctx.regions.regions)) if len(ctx.regions.neighbors[r]) >= 3)
    return ctx, hub, sorted(ctx.regions.neighbors[hub])[:3]


def set_up(ctx: SimContext, hub: int, around: list[int], seed: int) -> _Engine:
    engine = _Engine(ctx, random.Random(seed), 0.0, 1000.0)
    for pid, region in zip("abcd", [hub, *around], strict=True):
        engine.state.apply(make_event(K.FOUNDING, (pid,), region=region, population=500))
    engine.state.apply(culture("a", "ca"))
    engine.state.apply(join("b", "ca"))  # b shares a's culture
    engine.state.apply(culture("c", "cc", "drift", parent="ca"))  # c is related
    engine.state.apply(culture("d", "cd"))  # d is a stranger
    return engine


def test_kin_factor_is_exactly_one_when_the_effect_is_off() -> None:
    ctx, hub, around = hub_world(0.0)
    engine = set_up(ctx, hub, around, 0)
    for other in "bcd":
        assert engine._kin("a", other) == 1.0  # pyright: ignore[reportPrivateUsage]
    ctx2, hub2, around2 = hub_world(0.5)
    engine2 = set_up(ctx2, hub2, around2, 0)
    assert engine2._kin("a", "b") == 2.0  # pyright: ignore[reportPrivateUsage]
    assert engine2._kin("a", "c") == 1.5  # pyright: ignore[reportPrivateUsage]
    assert engine2._kin("a", "d") == 1.0  # pyright: ignore[reportPrivateUsage]


def pick_counts(affinity: float, act: str) -> dict[str, int]:
    ctx, hub, around = hub_world(affinity)
    picks = {"b": 0, "c": 0, "d": 0}
    for seed in range(600):
        engine = set_up(ctx, hub, around, seed)
        did = engine._try_alliance("a", 2.0) if act == "alliance" else engine._try_trade("a", 2.0)  # pyright: ignore[reportPrivateUsage]
        if did:
            picks[engine.events[-1].actors[1]] += 1
    return picks


@pytest.mark.parametrize("act", ["alliance", "trade"])
def test_kin_are_chosen_as_partners_more_often_and_strangers_least(act: str) -> None:
    picks = pick_counts(0.5, act)
    assert picks["b"] > picks["c"] > picks["d"]
    assert picks["b"] > 1.5 * picks["d"]  # weight 2 against 1


@pytest.mark.parametrize("act", ["alliance", "trade"])
def test_with_the_effect_off_kinship_changes_nothing(act: str) -> None:
    picks = pick_counts(0.0, act)
    assert all(150 <= n <= 250 for n in picks.values()), picks  # about 200 each


def war_targets(affinity: float) -> dict[str, int]:
    peoples = tuple(make_people(p, belligerence=1.0, martial=0.5) for p in "abcd")
    ctx = make_ctx(
        width=30,
        height=10,
        target=30,
        peoples=peoples,
        params=SimParams(culture_affinity=affinity),
    )
    hub = next(r for r in range(len(ctx.regions.regions)) if len(ctx.regions.neighbors[r]) >= 3)
    around = sorted(ctx.regions.neighbors[hub])[:3]
    hits = {"b": 0, "c": 0, "d": 0}
    for seed in range(600):
        engine = set_up(ctx, hub, around, seed)
        before = len(engine.events)
        engine._maybe_declare_war("a", 2.0)  # pyright: ignore[reportPrivateUsage]
        for e in engine.events[before:]:
            if (
                e.kind == K.WAR_DECLARED
                and e.actors[0] == "a"
                and not e.payload.get("intervention")
            ):
                hits[e.actors[1]] += 1
    return hits


def test_kin_are_attacked_less_often_and_the_cause_says_so() -> None:
    hits = war_targets(0.5)
    assert hits["d"] > hits["c"] > hits["b"]
    flat = war_targets(0.0)
    assert all(150 <= n <= 250 for n in flat.values()), flat


def test_a_war_against_kin_is_a_quarrel_among_kin() -> None:
    ctx, hub, around = hub_world(0.5)
    kindred = 0
    for seed in range(200):
        engine = set_up(ctx, hub, around, seed)
        engine._maybe_declare_war("a", 2.0)  # pyright: ignore[reportPrivateUsage]
        for e in engine.events:
            if (
                e.kind == K.WAR_DECLARED
                and e.actors[0] == "a"
                and not e.payload.get("intervention")
            ):
                assert (e.payload["cause"] == "kindred") == (e.actors[1] == "b")
                kindred += e.actors[1] == "b"
    assert kindred > 0


# ---- the pin: lore alone changes nothing ---------------------------------------------------------


def test_turning_the_effect_on_changes_the_history_and_off_does_not_depend_on_it() -> None:
    # (that the effect off leaves every decision as it was before cultures existed is pinned by
    # test_sim_hardening.py::test_lore_never_changes_the_simulations_decisions)
    off, on = replace(SimParams(), culture_affinity=0.0), SimParams()
    assert decisions_digest(busy_run(params=on).events) != decisions_digest(
        busy_run(params=off).events
    )
    assert digest(busy_run(params=on).events) != digest(busy_run(params=off).events)
    assert digest(busy_run(params=off).events) == digest(busy_run(params=off).events)


# ---- editing -----------------------------------------------------------------------------------


def test_equivalent_dm_culture_overrides_regenerate_the_same_history() -> None:
    p = busy()
    t = p.config.end_year / 4
    a = living_at(p, t)

    def override(ident: str, name: str) -> Event:
        body = {"id": ident, "name": name}
        return replace(
            dm_event(p, K.CULTURE, (a,), t, culture=body, reason="adoption"), id=f"dm-{ident}"
        )

    one = insert_event(p, override("dm-x", "Xanth")).project
    two = insert_event(p, override("dm-y", "Yarrow")).project
    assert one.events != two.events
    # both put a alone in a culture of its own: the same kinship, so the same wars follow
    assert decisions_digest(one.ordered_events()) == decisions_digest(two.ordered_events())
    assert_consistent(one)


# ---- pinned events ----------------------------------------------------------------------------


def realm_with_culture() -> tuple[SimContext, WorldState, list[int]]:
    from test_sim_split import realm

    state, owned = realm(6)
    state.apply(culture("a", "ca", name="Aldori", time=0.5))
    state.apply(culture("b", "cb", name="Bryn", time=0.5))
    return state.ctx, state, owned


def resumed(
    ctx: SimContext, state: WorldState, forced: list[Event], end: float = 40.0
) -> SimResult:
    engine = _Engine(ctx, random.Random(1), 1.0, end)
    return engine.resume(
        state, from_time=1.0, reserved_ids={e.id for e in forced}, forced=forced, past=[]
    )


def test_a_pinned_collapse_that_ends_the_parent_still_passes_on_its_culture() -> None:
    from test_sim_split import collapse_event

    ctx, state, owned = realm_with_culture()
    collapse = replace(collapse_event([owned[:3], owned[3:]], [0.5, 0.5], time=5.0), pinned=True)
    result = resumed(ctx, state, [collapse])
    assert not result.state.peoples["a"].alive  # the parent lost all its land
    first: dict[str, Event] = {}
    for e in result.events:
        if e.kind == K.CULTURE and e.actors[0] in ("succ0", "succ1"):
            first.setdefault(e.actors[0], e)
    assert set(first) == {"succ0", "succ1"}
    for e in first.values():
        assert e.payload["reason"] in ("birth", "drift")  # not a fresh, unrelated "founding"
        assert body(e).get("parent", body(e)["id"]) == "ca"
        assert result.state.kinship(e.actors[0], e.actors[0]) == 1.0


def test_a_pinned_culture_for_a_pinned_births_child_is_not_doubled_by_an_automatic_one() -> None:
    from test_sim_split import split_event

    ctx, state, owned = realm_with_culture()
    birth = replace(split_event(owned[-2:], time=5.0), pinned=True)
    mine = replace(join("rebels", "ca", "adoption", time=5.0), pinned=True)
    result = resumed(ctx, state, [birth, mine])
    for kind in (K.CULTURE,):
        at_birth = [
            e for e in result.events if e.kind == kind and e.actors == ("rebels",) and e.time == 5.0
        ]
        assert [e.id for e in at_birth] == [mine.id]  # only the DM's
    assert result.state.culture_of["rebels"] == "ca"
    ruled = [
        e
        for e in result.events
        if e.kind == K.SUCCESSION and e.actors == ("rebels",) and e.time == 5.0
    ]
    assert len(ruled) == 1  # the child is still crowned, once


def test_a_pinned_ruler_for_a_pinned_births_child_is_not_doubled_either() -> None:
    from test_sim_split import split_event

    ctx, state, owned = realm_with_culture()
    birth = replace(split_event(owned[-2:], time=5.0), pinned=True)
    figure = {"id": "dm-king", "name": "Aric"}
    king = replace(
        make_event_with(K.SUCCESSION, ("rebels",), 5.0, {"figure": figure, "reason": "secession"}),
        pinned=True,
    )
    result = resumed(ctx, state, [birth, king])
    ruled = [
        e
        for e in result.events
        if e.kind == K.SUCCESSION and e.actors == ("rebels",) and e.time == 5.0
    ]
    assert [e.id for e in ruled] == [king.id]
    assert result.state.rulers["rebels"].name == "Aric"


def test_a_pinned_join_of_a_culture_nobody_defined_becomes_a_visible_warning() -> None:
    ctx, state, _ = realm_with_culture()
    ghost = replace(join("a", "ghost", "adoption", time=3.0), pinned=True, id="dm-ghost")
    result = resumed(ctx, state, [ghost])
    warnings = [
        e
        for e in result.events
        if e.kind == K.NOTE and e.payload.get("warning") == "skipped_pinned_event"
    ]
    assert len(warnings) == 1
    assert "needs a name" in e_text(warnings[0])
    assert result.state.culture_of["a"] == "ca"  # untouched


def e_text(event: Event) -> str:
    return " ".join(str(v) for v in event.payload.values()) + event.text
