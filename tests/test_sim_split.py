"""Peoples that split: the reducer's split/collapse events and the engine's overextension rule."""

import random
import statistics
from dataclasses import replace
from typing import Any

import pytest
from pydantic import JsonValue, TypeAdapter

from mapsimulation.model import TRAIT_FIELDS, Event, EventKind, People, SimParams, derived_peoples
from mapsimulation.model import EventKind as K
from mapsimulation.sim.engine import SimResult, _Engine, simulate  # pyright: ignore[reportPrivateUsage]
from mapsimulation.sim.setup import assign_homes
from mapsimulation.sim.state import InvalidEventError, WorldState, pair_key
from sim_helpers import make_ctx, make_event, make_event_with, make_people, replay

PEOPLE = TypeAdapter(People)


def child_json(pid: str = "rebels", **fields: Any) -> JsonValue:
    child = replace(People(id=pid, name=pid.title(), origin="split"), **fields)
    data: JsonValue = PEOPLE.dump_python(child, mode="json")
    return data


def realm(n_regions: int = 6, **kwargs: Any) -> tuple[WorldState, list[int]]:
    """A state where ``a`` owns ``n_regions`` regions in a strip and ``b`` owns one elsewhere."""
    ctx = make_ctx(
        width=60, height=6, target=20, peoples=(make_people("a"), make_people("b")), **kwargs
    )
    strip = [r.id for r in sorted(ctx.regions.regions, key=lambda r: r.centroid[0])]
    assert len(strip) >= n_regions + 2
    state = WorldState(ctx, 0.0)
    state.apply(make_event(K.FOUNDING, ("a",), region=strip[0], population=600))
    for region in strip[1:n_regions]:
        state.apply(make_event(K.EXPANSION, ("a",), region=region))
    state.apply(make_event(K.FOUNDING, ("b",), region=strip[-1], population=300))
    return state, strip[:n_regions]


def split_event(
    regions: list[int],
    *,
    cause: str = "secession",
    share: float = 0.4,
    child: JsonValue = None,
    actors: tuple[str, ...] = ("a", "rebels"),
    time: float = 5.0,
) -> Event:
    return make_event_with(
        K.SPLIT,
        actors,
        time,
        {
            "child": child_json() if child is None else child,
            "cause": cause,
            "regions": regions,
            "population_share": share,
        },
    )


# ---- reducer: split --------------------------------------------------------------------------


def test_a_secession_moves_land_and_people_to_a_new_independent_people() -> None:
    state, owned = realm()
    before = state.population_at("a", 5.0)
    state.apply(split_event(owned[-2:], share=0.3))

    assert state.owner[owned[-1]] == "rebels"
    assert state.regions_of["rebels"] == set(owned[-2:])
    assert state.regions_of["a"] == set(owned[:-2])
    assert state.is_alive("rebels")
    assert state.person("rebels").origin == "split"
    assert state.knows("rebels")
    assert state.peoples["rebels"].population == pytest.approx(0.3 * before)
    assert state.peoples["a"].population == pytest.approx(0.7 * before)
    assert not state.wars  # a peaceful secession starts no war
    assert "rebels" in state.living()


def test_an_isolation_split_is_peaceful_like_a_secession() -> None:
    state, owned = realm()
    state.apply(split_event(owned[-1:], cause="isolation", share=0.2))
    assert state.owner[owned[-1]] == "rebels"
    assert state.person("rebels").origin == "split"
    assert not state.wars
    with pytest.raises(InvalidEventError, match="cause"):
        realm()[0].apply(split_event(owned[-1:], cause="boredom"))


def test_a_civil_war_split_opens_a_war_the_rebels_started() -> None:
    state, owned = realm()
    state.apply(split_event(owned[-2:], cause="civil_war"))
    war = state.wars[pair_key("a", "rebels")]
    assert (war.aggressor, war.defender) == ("rebels", "a")
    assert state.at_war("rebels")
    # it ends through the ordinary war_ended event, and the winner may take land
    state.apply(
        make_event_with(
            K.WAR_ENDED,
            ("rebels", "a"),
            9.0,
            {
                "outcome": "attacker_victory",
                "winner": "rebels",
                "loser": "a",
                "regions_taken": [owned[0]],
                "casualties": {"a": 0.2, "rebels": 0.1},
            },
        )
    )
    assert state.owner[owned[0]] == "rebels"
    assert not state.wars


def test_replaying_a_split_reproduces_the_state() -> None:
    state, owned = realm()
    events = (
        make_event(K.FOUNDING, ("a",), region=owned[0], population=600),
        *[make_event(K.EXPANSION, ("a",), region=r) for r in owned[1:]],
        split_event(owned[-2:], cause="civil_war"),
    )
    ctx = state.ctx
    assert replay(ctx, events).snapshot() == replay(ctx, events).snapshot()
    again = replay(ctx, events)
    assert again.copy().snapshot() == again.snapshot()
    assert "rebels" in again.copy().extra_peoples


@pytest.mark.parametrize(
    ("override", "match"),
    [
        ({"actors": ("b", "rebels")}, "does not belong to b"),
        ({"actors": ("ghost", "rebels")}, "not a living people"),
        ({"actors": ("a",)}, "exactly 2"),
        ({"actors": ("a", "other")}, "id must match"),
        ({"child": child_json("a")}, "id must match"),
        ({"child": child_json("rebels", origin="dm")}, "origin 'split'"),
        ({"child": {"id": "rebels"}}, "not valid"),
        ({"child": "rebels"}, "must be an object"),
        ({"child": None}, "must be an object"),
        ({"cause": "boredom"}, "cause must be"),
        ({"share": 0.0}, "between 0 and 1"),
        ({"share": 1.0}, "between 0 and 1"),
        ({"share": "half"}, "must be a number"),
        ({"share": 1e-12}, "needs between 1 and"),
    ],
)
def test_invalid_splits_are_rejected_and_change_nothing(
    override: dict[str, Any], match: str
) -> None:
    state, owned = realm()
    event = split_event(owned[-2:])
    payload = dict(event.payload)
    if "share" in override:
        payload["population_share"] = override["share"]
    for key in ("child", "cause"):
        if key in override:
            payload[key] = override[key]
    event = replace(event, payload=payload, actors=override.get("actors", event.actors))
    snapshot = state.snapshot()
    with pytest.raises(InvalidEventError, match=match):
        state.apply(event)
    assert state.snapshot() == snapshot


def test_a_split_must_leave_the_parent_a_region_and_use_regions_it_owns() -> None:
    state, owned = realm()
    for regions, match in [
        (owned, "must keep at least one region"),
        ([], "non-empty"),
        ([owned[0], owned[0]], "without repeats"),
        ([99999], "does not belong"),
        ([owned[0], "x"], "list of integers"),
    ]:
        with pytest.raises(InvalidEventError, match=match):
            state.apply(split_event(regions))  # type: ignore[arg-type]  # deliberately bad


def test_a_new_people_cannot_reuse_an_existing_id() -> None:
    state, owned = realm()
    state.apply(split_event(owned[-1:]))
    with pytest.raises(InvalidEventError, match="already exists"):
        state.apply(split_event(owned[-3:-2], time=6.0))  # 'rebels' again
    with pytest.raises(InvalidEventError, match="already exists"):
        state.apply(split_event(owned[-3:-2], child=child_json("b"), actors=("a", "b"), time=6.0))


# ---- reducer: collapse ------------------------------------------------------------------------


def collapse_event(groups: list[list[int]], shares: list[float], *, time: float = 5.0) -> Event:
    ids = [f"succ{i}" for i in range(len(groups))]
    return make_event_with(
        K.COLLAPSE,
        ("a", *ids),
        time,
        {
            "children": [
                {"child": child_json(i), "regions": g, "population_share": s}
                for i, g, s in zip(ids, groups, shares, strict=True)
            ]
        },
    )


def test_a_collapse_creates_several_peoples_and_the_parent_keeps_the_rest() -> None:
    state, owned = realm(8)
    before = state.population_at("a", 5.0)
    state.apply(collapse_event([owned[5:7], owned[7:8]], [0.25, 0.15]))
    assert state.regions_of["succ0"] == set(owned[5:7])
    assert state.regions_of["succ1"] == {owned[7]}
    assert state.regions_of["a"] == set(owned[:5])
    assert state.is_alive("a")
    assert state.peoples["succ0"].population == pytest.approx(0.25 * before)
    assert state.peoples["a"].population == pytest.approx(0.6 * before)
    assert set(state.extra_peoples) == {"succ0", "succ1"}


def test_a_parent_left_with_no_land_dies_out_like_an_extinction() -> None:
    state, owned = realm(4)
    state.apply(make_event(K.ALLIANCE, ("a", "b"), time=1.0))
    state.apply(collapse_event([owned[:2], owned[2:]], [0.5, 0.5]))
    assert not state.is_alive("a")
    assert state.regions_of["a"] == set()
    assert not state.alliances  # its treaties went with it
    assert state.is_alive("succ0")
    assert state.is_alive("succ1")


@pytest.mark.parametrize(
    ("groups", "shares", "match"),
    [
        ([[0], [0]], [0.2, 0.2], "cannot share a region"),
        ([[0], [1]], [0.6, 0.6], "more than all"),
        ([[0], [1]], [0.2, 0.0], "between 0 and 1"),
        ([[0], [99999]], [0.2, 0.2], "does not belong"),
        ([[0]], [0.2], "2 to 6 successors"),
        ([[i] for i in range(7)], [0.05] * 7, "2 to 6 successors"),
    ],
)
def test_invalid_collapses_are_rejected_atomically(
    groups: list[list[int]], shares: list[float], match: str
) -> None:
    state, owned = realm(8)
    event = collapse_event([[owned[i] if i < 99 else i for i in g] for g in groups], shares)
    if any(99999 in g for g in groups):
        event = collapse_event(groups, shares)
    snapshot = state.snapshot()
    with pytest.raises(InvalidEventError, match=match):
        state.apply(event)
    assert state.snapshot() == snapshot  # even when a later successor was the invalid one


def test_a_collapse_must_list_every_successor() -> None:
    state, owned = realm(8)
    event = collapse_event([owned[5:6], owned[6:7]], [0.1, 0.1])
    broken = replace(event, payload={"children": event.payload["children"][:1]})  # type: ignore[index]
    with pytest.raises(InvalidEventError, match="one entry per successor"):
        state.apply(broken)


def test_children_in_events_are_the_peoples_born_in_the_history() -> None:
    _, owned = realm()
    event = split_event(owned[-2:])
    assert [p.id for p in derived_peoples([event])] == ["rebels"]
    malformed = replace(event, payload={"child": {"id": "x"}})
    assert derived_peoples([malformed]) == ()
    assert derived_peoples([make_event(K.NOTE, ("a",))]) == ()


# ---- engine ---------------------------------------------------------------------------------


def overextended(
    n_regions: int = 8, *, cohesion: float = 0.5, **params: Any
) -> tuple[_Engine, list[int]]:
    """An engine whose people ``a`` holds ``n_regions`` of the map's regions."""
    ctx = make_ctx(
        width=200,
        height=6,
        target=12,
        peoples=(make_people("a", cohesion=cohesion), make_people("b")),
        params=SimParams(**params),
        splits=True,
    )
    engine = _Engine(ctx, random.Random(0), 0.0, 1000.0)
    strip = [r.id for r in sorted(ctx.regions.regions, key=lambda r: r.centroid[0])]
    engine.state.apply(make_event(K.FOUNDING, ("a",), region=strip[0], population=900))
    for region in strip[1:n_regions]:
        engine.state.apply(make_event(K.EXPANSION, ("a",), region=region))
    engine.state.apply(make_event(K.FOUNDING, ("b",), region=strip[-1], population=300))
    return engine, strip[:n_regions]


def count_splits(n_regions: int, *, cohesion: float = 0.5, seeds: int = 300, **params: Any) -> int:
    hits = 0
    for seed in range(seeds):
        engine, _ = overextended(n_regions, cohesion=cohesion, **params)
        engine.rng = random.Random(seed)
        hits += engine._try_split("a", 1.0)  # pyright: ignore[reportPrivateUsage]
    return hits


def test_a_well_bound_people_never_splits_and_takes_no_random_draw() -> None:
    engine, _ = overextended(4, cohesion_share=0.5)  # 4 of ~100 regions against a 25% limit
    state = engine.rng.getstate()
    assert not engine._try_split("a", 1.0)  # pyright: ignore[reportPrivateUsage]
    assert engine.rng.getstate() == state  # (so non-splitting worlds keep their old histories)


def test_overextended_peoples_split_and_bigger_ones_split_more() -> None:
    modest = count_splits(15, split_chance=0.5, cohesion_share=0.1)
    huge = count_splits(60, split_chance=0.5, cohesion_share=0.1)
    assert modest > 0
    assert huge > modest


def test_cohesion_holds_a_realm_together() -> None:
    loose = count_splits(10, cohesion=0.0, split_chance=0.5, cohesion_share=0.1)
    bound = count_splits(10, cohesion=1.0, split_chance=0.5, cohesion_share=0.1)
    assert loose > bound + 20


def test_split_chance_zero_turns_splitting_off() -> None:
    assert count_splits(40, split_chance=0.0, cohesion_share=0.1) == 0


def test_no_splits_while_the_world_is_full() -> None:
    assert count_splits(40, split_chance=1.0, cohesion_share=0.1, max_peoples=2) == 0


def test_a_people_with_a_pending_pinned_extinction_does_not_split() -> None:
    engine, _ = overextended(40, split_chance=1.0, cohesion_share=0.1)
    engine.pending["extinct"].add(frozenset(("a",)))
    assert not engine._try_split("a", 1.0)  # pyright: ignore[reportPrivateUsage]


def test_an_emitted_split_is_a_valid_event_with_a_well_formed_child() -> None:
    for seed in range(60):
        engine, _ = overextended(30, split_chance=1.0, cohesion_share=0.1)
        engine.rng = random.Random(seed)
        if engine._try_split("a", 1.0):  # pyright: ignore[reportPrivateUsage]
            break
    else:
        pytest.fail("no split happened")
    (event,) = [e for e in engine.events if e.kind in (K.SPLIT, K.COLLAPSE)]
    children = derived_peoples([event])
    assert [c.id for c in children] == list(event.actors[1:])
    for child in children:
        assert child.origin == "split"
        assert all(0.05 <= getattr(child, f) <= 0.95 for f in TRAIT_FIELDS)
        assert child.name.casefold() not in {"a", "b"}
        assert engine.state.is_alive(child.id)
        assert any(i.kind == "act" and i.people == child.id for i in engine.queue)


def test_a_civil_war_is_scheduled_to_end() -> None:
    for seed in range(200):
        engine, _ = overextended(30, split_chance=1.0, cohesion_share=0.1)
        engine.rng = random.Random(seed)
        engine._try_split("a", 1.0)  # pyright: ignore[reportPrivateUsage]
        civil = [e for e in engine.events if e.payload.get("cause") == "civil_war"]
        if civil:
            key = pair_key(*civil[0].actors)
            assert key in engine.state.wars
            assert any(i.kind == "resolve" and i.war == key for i in engine.queue)
            return
    pytest.fail("no civil war happened in 200 tries")


def test_a_shattering_realm_collapses_into_several_peoples() -> None:
    seen = 0
    for seed in range(300):
        engine, _ = overextended(
            40, split_chance=1.0, cohesion_share=0.05, collapse_share=0.3, max_peoples=50
        )
        engine.rng = random.Random(seed)
        engine._try_split("a", 1.0)  # pyright: ignore[reportPrivateUsage]
        collapses = [e for e in engine.events if e.kind == K.COLLAPSE]
        if collapses:
            seen += 1
            assert len(collapses[0].actors) >= 3
            assert engine.state.is_alive("a")  # the parent survives as the rump state
    assert seen > 20


# ---- whole histories ---------------------------------------------------------------------------


def run_world(seed: int, *, split_chance: float, end: float = 3000.0, n: int = 6) -> SimResult:
    peoples = tuple(make_people(f"p{i}") for i in range(n))
    ctx = make_ctx(
        width=60,
        height=40,
        target=60,
        peoples=peoples,
        params=SimParams(split_chance=split_chance),
        splits=split_chance > 0,
    )
    homes = assign_homes(peoples, ctx, random.Random(seed))
    return simulate(ctx, homes, rng=random.Random(seed), start=0.0, end=end)


def top_share(result: SimResult) -> float:
    owners = [o for o in result.state.owner if o is not None]
    return max(owners.count(o) for o in set(owners)) / len(owners)


def test_splitting_keeps_one_people_from_dominating_a_long_history() -> None:
    off = [top_share(run_world(s, split_chance=0.0)) for s in range(8)]
    on = [top_share(run_world(s, split_chance=0.08)) for s in range(8)]
    assert statistics.mean(on) < statistics.mean(off) - 0.1
    living_on = [len(run_world(s, split_chance=0.08).state.living()) for s in range(8)]
    living_off = [len(run_world(s, split_chance=0.0).state.living()) for s in range(8)]
    assert statistics.mean(living_on) > statistics.mean(living_off)


def test_split_histories_replay_exactly_and_are_deterministic() -> None:
    for seed in range(6):
        result = run_world(seed, split_chance=0.2, end=1500.0)
        ctx = make_ctx(
            width=60,
            height=40,
            target=60,
            peoples=tuple(make_people(f"p{i}") for i in range(6)),
            splits=True,
        )
        assert replay(ctx, result.events).snapshot() == result.state.snapshot()
        assert run_world(seed, split_chance=0.2, end=1500.0).events == result.events
        born = derived_peoples(result.events)
        assert {p.id for p in born} == set(result.state.extra_peoples)
        assert len({p.id for p in born}) == len(born)


def test_an_event_ordering_with_a_split_has_no_stray_kinds() -> None:
    result = run_world(3, split_chance=0.3, end=2000.0)
    assert any(e.kind == EventKind.SPLIT for e in result.events)


# ---- which events count as births --------------------------------------------------------------


def test_only_well_aligned_events_define_peoples() -> None:
    _, owned = realm()
    good = split_event(owned[-2:])
    assert [p.id for p in derived_peoples([good])] == ["rebels"]
    for bad in (
        replace(good, actors=()),  # no parent
        replace(good, actors=("a",)),  # no child slot
        replace(good, actors=("a", "other")),  # the child is not in its slot
        replace(good, actors=("a", "rebels", "b")),  # too many actors for a split
    ):
        assert derived_peoples([bad]) == ()
    collapse = collapse_event([owned[3:4], owned[4:5]], [0.1, 0.1])
    assert [p.id for p in derived_peoples([collapse])] == ["succ0", "succ1"]
    assert derived_peoples([replace(collapse, actors=collapse.actors[:-1])]) == ()
    crowded = [owned[i : i + 1] for i in range(len(owned))] * 2
    assert derived_peoples([collapse_event(crowded[:7], [0.01] * 7)]) == ()  # over the limit


def test_the_first_birth_of_an_id_wins() -> None:
    _, owned = realm()
    early, late = split_event(owned[-2:], time=5.0), split_event(owned[-3:-2], time=9.0)
    assert len(derived_peoples([late, early])) == 1


def test_a_new_people_cannot_take_an_existing_peoples_name() -> None:
    state, owned = realm()
    twin = child_json("twin", name="A")  # the name of the DM's people "a"
    with pytest.raises(InvalidEventError, match="already has that name"):
        state.apply(split_event(owned[-2:], child=twin, actors=("a", "twin")))
    state.apply(split_event(owned[-2:]))
    other = child_json("other", name="REBELS")  # case does not matter
    with pytest.raises(InvalidEventError, match="already has that name"):
        state.apply(split_event(owned[:1], child=other, actors=("a", "other"), time=6.0))


def test_a_world_cannot_hold_more_peoples_than_the_limit(monkeypatch: pytest.MonkeyPatch) -> None:
    import mapsimulation.sim.state as state_module

    monkeypatch.setattr(state_module, "MAX_TOTAL_PEOPLES", 2)  # a and b already fill it
    state, owned = realm()
    with pytest.raises(InvalidEventError, match="at most 2 peoples"):
        state.apply(split_event(owned[-2:]))


# ---- names, limits and degenerate cases --------------------------------------------------------


def test_collapse_successors_never_share_a_name_or_id(monkeypatch: pytest.MonkeyPatch) -> None:
    import mapsimulation.sim.engine as engine_module

    def same_name(rng: random.Random) -> str:
        return "Samefolk"

    monkeypatch.setattr(engine_module, "make_name", same_name)  # worst case
    made = 0
    for seed in range(40):
        engine, _ = overextended(
            40, split_chance=1.0, cohesion_share=0.05, collapse_share=0.2, max_peoples=50
        )
        engine.rng = random.Random(seed)
        before = len(engine.events)
        engine._try_split("a", 1.0)  # pyright: ignore[reportPrivateUsage]
        for event in engine.events[before:]:
            if event.kind == K.COLLAPSE:
                made += 1
                children = derived_peoples([event])
                assert len({c.id for c in children}) == len(children) == len(event.actors) - 1
                assert len({c.name.casefold() for c in children}) == len(children)
    assert made > 0


def test_a_long_name_cannot_trap_the_id_search(monkeypatch: pytest.MonkeyPatch) -> None:
    import mapsimulation.sim.engine as engine_module

    def long_name(rng: random.Random) -> str:
        return "X" * 40

    monkeypatch.setattr(engine_module, "make_name", long_name)
    engine, _ = overextended(12)
    first = engine._new_people(make_people("a"))  # pyright: ignore[reportPrivateUsage]
    second = engine._new_people(make_people("a"), [first])  # pyright: ignore[reportPrivateUsage]
    assert first.id != second.id
    assert len(first.id) <= 32
    assert len(second.id) <= 32


def test_peoples_that_pinned_events_will_create_are_not_taken_by_earlier_births() -> None:
    engine, owned = overextended(12)
    engine.reserved_peoples.extend(derived_peoples([split_event(owned[-1:])]))
    for seed in range(200):
        engine.rng = random.Random(seed)
        child = engine._new_people(make_people("a"))  # pyright: ignore[reportPrivateUsage]
        assert child.id != "rebels"
        assert child.name.casefold() != "rebels"


def test_neither_side_of_a_split_is_left_too_small_to_survive() -> None:
    engine, _ = overextended(30, split_chance=1.0, cohesion_share=0.05, min_viable_population=400.0)
    engine.state.peoples["a"].population = 500.0  # a share either way leaves one under 800
    for seed in range(60):
        engine.rng = random.Random(seed)
        assert not engine._try_split("a", 0.0)  # pyright: ignore[reportPrivateUsage]
    assert not [e for e in engine.events if e.kind in (K.SPLIT, K.COLLAPSE)]


def test_a_collapse_respects_the_hard_people_limit() -> None:
    for seed in range(100):
        engine, _ = overextended(
            40, split_chance=1.0, cohesion_share=0.05, collapse_share=0.2, max_peoples=4
        )
        engine.rng = random.Random(seed)
        engine._try_split("a", 1.0)  # pyright: ignore[reportPrivateUsage]
        assert len(engine.state.living()) <= 4


@pytest.mark.parametrize("regions", [3, 4])
def test_a_small_holding_still_splits_when_a_collapse_is_impossible(regions: int) -> None:
    done = 0
    for seed in range(150):
        engine, _ = overextended(
            regions, split_chance=1.0, cohesion_share=0.001, collapse_share=0.0, max_peoples=50
        )
        engine.rng = random.Random(seed)
        done += engine._try_split("a", 1.0)  # pyright: ignore[reportPrivateUsage]
    assert done > 100  # (a failed collapse falls back to an ordinary split)


def test_the_reducer_refuses_two_successors_with_the_same_name() -> None:
    state, owned = realm(8)
    twin = child_json("succ1", name="Succ0")
    event = collapse_event([owned[5:6], owned[6:7]], [0.1, 0.1])
    entries = list(event.payload["children"])  # type: ignore[call-overload]
    entries[1] = {**entries[1], "child": twin}
    with pytest.raises(InvalidEventError, match="distinct ids and names"):
        state.apply(replace(event, payload={"children": entries}))


def test_the_engine_stops_splitting_before_the_reducers_births_cap(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import mapsimulation.sim.engine as engine_module

    monkeypatch.setattr(engine_module, "MAX_TOTAL_PEOPLES", 2)  # a and b already fill it
    assert (
        count_splits(40, split_chance=1.0, cohesion_share=0.05, collapse_share=0.2, max_peoples=50)
        == 0
    )


def components(engine: _Engine, regions: list[int]) -> list[set[int]]:
    """The land-connected pieces of ``regions``."""
    left = set(regions)
    pieces: list[set[int]] = []
    while left:
        piece: set[int] = set()
        todo = [min(left)]
        while todo:
            r = todo.pop()
            if r in piece:
                continue
            piece.add(r)
            todo.extend(engine.ctx.regions.neighbors_of(r) & left)
        pieces.append(piece)
        left -= piece
    return pieces


def test_a_breakaway_province_never_jumps_a_gap_in_the_realm() -> None:
    engine, strip = overextended(10)
    cut_off = strip[4]  # its land neighbours are not held, but the others are nearer by distance
    held = [strip[0], strip[1], cut_off]
    assert not engine.ctx.regions.neighbors_of(cut_off) & set(held)
    province = engine._breakaway(held, 2)  # pyright: ignore[reportPrivateUsage]
    assert province == [cut_off]  # nearest-by-distance would have jumped to strip[0] or [1]


@pytest.mark.parametrize("seed", range(10))
def test_a_breakaway_province_is_one_connected_piece(seed: int) -> None:
    engine, strip = overextended(10)
    engine.rng = random.Random(seed)
    province = engine._breakaway(strip, 4)  # pyright: ignore[reportPrivateUsage]
    assert len(province) == 4
    assert len(components(engine, province)) == 1


@pytest.mark.parametrize("parts", [2, 3, 5])
@pytest.mark.parametrize("map_seed", range(4))
def test_collapse_groups_partition_the_realm_and_follow_land_borders(
    parts: int, map_seed: int
) -> None:
    ctx = make_ctx(
        width=40,
        height=30,
        target=40,
        peoples=(make_people("a"),),
        splits=True,
        map_seed=map_seed,
    )
    engine = _Engine(ctx, random.Random(0), 0.0, 1000.0)
    owned = [r.id for r in ctx.regions.regions]
    groups = engine._partition(owned, parts)  # pyright: ignore[reportPrivateUsage]
    assert groups is not None
    assert len(groups) == parts - 1
    flat = [r for g in groups for r in g]
    assert len(flat) == len(set(flat))
    assert set(flat) <= set(owned)
    assert all(groups)
    whole = components(engine, owned)
    for g in groups:
        # every piece of a group is either grown from its seed (at most one) or a whole landmass
        loose = [c for c in components(engine, g) if c not in whole]
        assert len(loose) <= 1


def test_a_skipped_event_naming_a_vanished_people_says_why_it_will_keep_being_skipped() -> None:
    engine, _ = overextended(4)
    ghost = make_event(K.ALLIANCE, ("a", "regenerated-child"), time=5.0)
    engine._skip_forced(ghost, "unknown people")  # pyright: ignore[reportPrivateUsage]
    note = engine.events[-1]
    assert "split are regenerated" in note.text
    engine._skip_forced(  # pyright: ignore[reportPrivateUsage]
        make_event(K.ALLIANCE, ("a", "b"), time=6.0), "not allowed"
    )
    assert "regenerated" not in engine.events[-1].text
