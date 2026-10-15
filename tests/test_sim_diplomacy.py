"""Alliances: reducer rules and engine behavior (forming, lapsing, betrayal, joining wars)."""

import random

import numpy as np
import pytest

from mapsimulation.mapgrid import Terrain
from mapsimulation.model import TRAIT_FIELDS, Event, EventKind, SimParams
from mapsimulation.sim.engine import SimResult, _Engine, _Scheduled, simulate  # pyright: ignore[reportPrivateUsage]
from mapsimulation.sim.setup import assign_homes
from mapsimulation.sim.state import InvalidEventError, SimContext, WorldState, pair_key
from sim_helpers import make_ctx, make_event, make_event_with, make_people
from test_sim_engine import check_history

K = EventKind
PLAINS = int(Terrain.PLAINS)


def trio(**params: object) -> SimContext:
    """Three peoples on a plains map; regions 0.. are taken in order by a, b, c."""
    peoples = tuple(make_people(pid, sociability=1.0, mercantilism=1.0, honor=1.0) for pid in "abc")
    return make_ctx(width=30, height=10, target=40, peoples=peoples, params=SimParams(**params))  # type: ignore[arg-type]


def found(state: WorldState, **homes: int) -> None:
    for pid, region in homes.items():
        state.apply(make_event(K.FOUNDING, (pid,), region=region, population=500))


def fresh() -> WorldState:
    state = WorldState(trio(), 0.0)
    found(state, a=0, b=1, c=2)
    return state


# ---- reducer ----------------------------


def test_an_alliance_is_recorded_and_queryable() -> None:
    state = fresh()
    state.apply(make_event(K.ALLIANCE, ("a", "b"), time=3.0))
    assert state.alliances == {pair_key("a", "b"): 3.0}
    assert state.allies_of("a") == ["b"]
    assert state.allies_of("b") == ["a"]
    assert state.allies_of("c") == []


def test_alliance_rules() -> None:
    state = fresh()
    state.apply(make_event(K.ALLIANCE, ("a", "b"), time=1.0))
    with pytest.raises(InvalidEventError, match="already allied"):
        state.apply(make_event(K.ALLIANCE, ("b", "a"), time=2.0))
    with pytest.raises(InvalidEventError, match="not a living"):
        state.apply(make_event(K.ALLIANCE, ("a", "ghost"), time=2.0))
    with pytest.raises(InvalidEventError, match="exactly 2"):
        state.apply(make_event(K.ALLIANCE, ("a",), time=2.0))
    state.apply(make_event(K.WAR_DECLARED, ("a", "c"), time=2.0))
    with pytest.raises(InvalidEventError, match="at war and cannot ally"):
        state.apply(make_event(K.ALLIANCE, ("a", "c"), time=3.0))


def test_allies_cannot_go_to_war_until_the_treaty_is_broken() -> None:
    state = fresh()
    state.apply(make_event(K.ALLIANCE, ("a", "b"), time=1.0))
    with pytest.raises(InvalidEventError, match="break the treaty first"):
        state.apply(make_event(K.WAR_DECLARED, ("a", "b"), time=2.0))
    state.apply(make_event(K.TREATY_BROKEN, ("a", "b"), time=2.0, reason="betrayal"))
    state.apply(make_event(K.WAR_DECLARED, ("a", "b"), time=2.0))
    assert state.at_war("a")
    assert not state.alliances
    assert state.last_treaty_end == {pair_key("a", "b"): 2.0}


def test_treaty_broken_needs_an_existing_alliance_and_valid_reason() -> None:
    state = fresh()
    with pytest.raises(InvalidEventError, match="not allied"):
        state.apply(make_event(K.TREATY_BROKEN, ("a", "b"), time=1.0))
    state.apply(make_event(K.ALLIANCE, ("a", "b"), time=1.0))
    with pytest.raises(InvalidEventError, match="reason must be text"):
        state.apply(make_event(K.TREATY_BROKEN, ("a", "b"), time=2.0, reason=5))
    assert state.alliances  # a rejected event changes nothing
    state.apply(make_event(K.TREATY_BROKEN, ("b", "a"), time=2.0))  # order does not matter
    assert not state.alliances


def test_extinction_ends_the_dead_peoples_alliances_and_only_those() -> None:
    state = fresh()
    state.apply(make_event(K.ALLIANCE, ("a", "b"), time=1.0))
    state.apply(make_event(K.ALLIANCE, ("b", "c"), time=1.0))
    state.apply(make_event(K.EXTINCTION, ("a",), time=2.0))
    assert set(state.alliances) == {pair_key("b", "c")}


@pytest.mark.parametrize(
    ("payload", "match"),
    [
        ({"intervention": "yes"}, "intervention must be true or false"),
        ({"on_behalf_of": 7}, "on_behalf_of must be a known people"),
        ({"on_behalf_of": "ghost"}, "on_behalf_of must be a known people"),
    ],
)
def test_war_declaration_payload_validation(payload: dict[str, object], match: str) -> None:
    state = fresh()
    with pytest.raises(InvalidEventError, match=match):
        state.apply(make_event_with(K.WAR_DECLARED, ("a", "b"), 1.0, payload))
    assert not state.wars
    state.apply(
        make_event_with(
            K.WAR_DECLARED, ("a", "b"), 1.0, {"intervention": True, "on_behalf_of": "c"}
        )
    )
    assert state.at_war("a")


def test_alliances_survive_copy_and_show_up_in_snapshots() -> None:
    state = fresh()
    before = state.snapshot()
    state.apply(make_event(K.ALLIANCE, ("a", "b"), time=1.0))
    assert state.snapshot() != before
    clone = state.copy()
    clone.apply(make_event(K.TREATY_BROKEN, ("a", "b"), time=2.0))
    assert state.alliances
    assert not clone.alliances
    assert clone.snapshot() != state.snapshot()


# ---- engine: forming alliances ----------------------------


def engine_for(ctx: SimContext, seed: int = 0) -> _Engine:
    return _Engine(ctx, random.Random(seed), 0.0, 1000.0)


def neighbours_abc(ctx: SimContext) -> tuple[int, int, int]:
    """Three mutually bordering regions (a triangle) if the map has one, else a chain."""
    regs = ctx.regions
    for r, ns in enumerate(regs.neighbors):
        for n in sorted(ns):
            for m in sorted(regs.neighbors[n] & ns):
                return r, n, m
    chain = sorted(regs.regions, key=lambda x: x.centroid[0])
    return chain[0].id, chain[1].id, chain[2].id


def test_diplomatic_neighbours_swear_alliances_and_the_treaty_is_scheduled_to_lapse() -> None:
    ctx = trio(alliance_chance=1.0)
    a, b, c = neighbours_abc(ctx)
    engine = engine_for(ctx)
    found(engine.state, a=a, b=b, c=c)
    assert engine._try_alliance("a", 1.0)  # pyright: ignore[reportPrivateUsage]
    (event,) = engine.events
    assert event.kind == K.ALLIANCE
    assert event.actors[0] == "a"
    assert "alliance" in event.text
    assert [item.kind for item in engine.queue] == ["lapse"]
    assert engine.queue[0].war_started == 1.0


def test_no_alliance_without_diplomacy_or_without_contact() -> None:
    ctx = trio(alliance_chance=1.0)
    a, b, c = neighbours_abc(ctx)
    cold = _Engine(ctx, random.Random(0), 0.0, 100.0)
    for pid in "abc":
        ctx.peoples[pid] = make_people(pid, sociability=0.0, mercantilism=0.0, honor=0.0)
    found(cold.state, a=a, b=b, c=c)
    assert not any(cold._try_alliance("a", 1.0) for _ in range(50))  # pyright: ignore[reportPrivateUsage]

    ctx2 = trio(alliance_chance=1.0)
    far = sorted(ctx2.regions.regions, key=lambda r: r.centroid[0])
    lonely = engine_for(ctx2)
    found(lonely.state, a=far[0].id, b=far[-1].id)  # opposite ends of a long strip
    assert not lonely._try_alliance("a", 1.0)  # pyright: ignore[reportPrivateUsage]


def test_peoples_at_war_or_already_allied_or_freshly_split_do_not_ally() -> None:
    ctx = trio(alliance_chance=1.0)
    a, b, c = neighbours_abc(ctx)

    def attempts(prepare: list[Event]) -> int:
        successes = 0
        for seed in range(30):
            engine = engine_for(ctx, seed)
            found(engine.state, a=a, b=b)
            for event in prepare:
                engine.state.apply(event)
            successes += engine._try_alliance("a", 5.0)  # pyright: ignore[reportPrivateUsage]
        return successes

    assert attempts([]) == 30
    assert attempts([make_event(K.WAR_DECLARED, ("a", "b"), time=1.0)]) == 0
    assert attempts([make_event(K.ALLIANCE, ("a", "b"), time=1.0)]) == 0
    broken = [
        make_event(K.ALLIANCE, ("a", "b"), time=1.0),
        make_event(K.TREATY_BROKEN, ("a", "b"), time=2.0),
    ]
    assert attempts(broken) == 0  # within truce_years of the split
    ctx_late = engine_for(ctx)
    found(ctx_late.state, a=a, b=b)
    for event in broken:
        ctx_late.state.apply(event)
    assert ctx_late._try_alliance("a", 2.0 + ctx.params.truce_years + 1)  # pyright: ignore[reportPrivateUsage]
    del c


def test_the_enemy_of_my_neighbour_is_my_friend() -> None:
    peoples = tuple(
        make_people(pid, sociability=1.0, mercantilism=1.0, honor=1.0) for pid in "abcd"
    )
    ctx = make_ctx(
        width=30, height=10, target=30, peoples=peoples, params=SimParams(alliance_chance=1.0)
    )
    hub = next(r for r in range(len(ctx.regions.regions)) if len(ctx.regions.neighbors[r]) >= 3)
    b, c, d = sorted(ctx.regions.neighbors[hub])[:3]
    picks = {"b": 0, "c": 0, "d": 0}
    for seed in range(600):
        engine = engine_for(ctx, seed)
        found(engine.state, a=hub, b=b, c=c, d=d)
        engine.state.apply(make_event(K.WAR_DECLARED, ("c", "d"), time=1.0))  # a is at peace
        assert not engine.state.at_war("a")  # the state the engine can actually be in
        if engine._try_alliance("a", 2.0):  # pyright: ignore[reportPrivateUsage]
            picks[engine.events[-1].actors[1]] += 1
    assert picks["b"] > 0
    assert picks["c"] + picks["d"] > 3.5 * picks["b"]  # weight 3 each vs 1 -> about 6x


def test_allies_are_capped_per_people() -> None:
    peoples = tuple(
        make_people(pid, sociability=1.0, mercantilism=1.0, honor=1.0) for pid in "abcde"
    )
    ctx = make_ctx(
        width=30, height=10, target=30, peoples=peoples, params=SimParams(alliance_chance=1.0)
    )
    hub = next(r for r in range(len(ctx.regions.regions)) if len(ctx.regions.neighbors[r]) >= 4)
    around = sorted(ctx.regions.neighbors[hub])[:4]
    engine = engine_for(ctx)
    found(engine.state, a=hub, b=around[0], c=around[1], d=around[2], e=around[3])
    for partner in "bcd":
        engine.state.apply(make_event(K.ALLIANCE, ("a", partner), time=1.0))
    assert not engine._try_alliance("a", 2.0)  # pyright: ignore[reportPrivateUsage]  # a is full


def test_a_candidate_who_already_has_three_allies_is_not_approached() -> None:
    peoples = tuple(
        make_people(pid, sociability=1.0, mercantilism=1.0, honor=1.0) for pid in "abcde"
    )
    ctx = make_ctx(
        width=120, height=3, target=36, peoples=peoples, params=SimParams(alliance_chance=1.0)
    )
    leaf = next(r for r, ns in enumerate(ctx.regions.neighbors) if len(ns) == 1)
    (only_neighbour,) = ctx.regions.neighbors[leaf]
    spare = [r for r in range(len(ctx.regions.regions)) if r not in (leaf, only_neighbour)]

    def build(extra_allies: bool) -> _Engine:
        engine = engine_for(ctx)
        found(engine.state, a=only_neighbour, b=leaf, c=spare[0], d=spare[1], e=spare[2])
        if extra_allies:  # `a` (the leaf's only neighbour) is allied with c, d and e already
            for partner in "cde":
                engine.state.apply(make_event(K.ALLIANCE, ("a", partner), time=1.0))
        return engine

    assert build(extra_allies=False)._try_alliance("b", 2.0)  # pyright: ignore[reportPrivateUsage]
    assert not build(extra_allies=True)._try_alliance("b", 2.0)  # pyright: ignore[reportPrivateUsage]


def test_the_partners_diplomacy_matters_too() -> None:
    ctx = make_ctx(
        width=30,
        height=10,
        target=30,
        peoples=(
            # mercantilism and honor are maxed for both: only sociability may set the odds
            make_people("a", sociability=1.0, mercantilism=1.0, honor=1.0),
            make_people("b", sociability=0.0, mercantilism=1.0, honor=1.0),
        ),
        params=SimParams(alliance_chance=1.0),
    )
    a, b = (r for r in neighbours_pair(ctx))
    hits = 0
    for seed in range(1000):
        engine = engine_for(ctx, seed)
        found(engine.state, a=a, b=b)
        hits += engine._try_alliance("a", 1.0)  # pyright: ignore[reportPrivateUsage]
    assert 0.42 < hits / 1000 < 0.58  # (1.0 + 0.0) / 2


def neighbours_pair(ctx: SimContext) -> tuple[int, int]:
    a = next(r for r, ns in enumerate(ctx.regions.neighbors) if ns)
    return a, sorted(ctx.regions.neighbors[a])[0]


def test_peoples_across_a_sea_link_can_ally() -> None:
    cells = np.zeros((10, 24), dtype=np.uint8)
    cells[:, :10] = PLAINS
    cells[:, 14:] = PLAINS
    ctx = make_ctx(
        cells,
        target=100,
        params=SimParams(alliance_chance=1.0),
        peoples=(
            make_people("a", sociability=1.0, mercantilism=1.0, honor=1.0),
            make_people("b", sociability=1.0, mercantilism=1.0, honor=1.0),
        ),
    )
    assert ctx.sea[0] == frozenset({1})
    engine = engine_for(ctx)
    found(engine.state, a=0, b=1)
    assert not ctx.regions.neighbors[0]  # no land contact: only the sea link
    assert engine._try_alliance("a", 1.0)  # pyright: ignore[reportPrivateUsage]


def test_an_alliance_lasts_at_least_a_year_even_on_a_tiny_draw(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    ctx = trio(alliance_chance=1.0)
    a, b, c = neighbours_abc(ctx)
    engine = engine_for(ctx)
    found(engine.state, a=a, b=b, c=c)

    def no_wait(rate: float) -> float:
        return 0.0

    monkeypatch.setattr(engine.rng, "expovariate", no_wait)
    assert engine._try_alliance("a", 5.0)  # pyright: ignore[reportPrivateUsage]
    assert engine.queue[0].time == 6.0


def test_switched_off_diplomacy_draws_no_random_numbers() -> None:
    ctx = trio(alliance_chance=0.0, trade_chance=0.0)
    a, b, c = neighbours_abc(ctx)
    engine = engine_for(ctx)
    found(engine.state, a=a, b=b, c=c)
    before = engine.rng.getstate()
    assert not engine._try_alliance("a", 1.0)  # pyright: ignore[reportPrivateUsage]
    assert not engine._try_trade("a", 1.0)  # pyright: ignore[reportPrivateUsage]
    assert engine.rng.getstate() == before


def test_the_snapshot_distinguishes_states_that_differ_only_in_alliances() -> None:
    allied = fresh()
    plain = fresh()
    allied.apply(make_event(K.ALLIANCE, ("a", "b"), time=0.0))
    plain.apply(make_event(K.NOTE, time=0.0))  # same clock, same everything else
    assert allied.now == plain.now
    assert allied.last_treaty_end == plain.last_treaty_end
    assert allied.snapshot() != plain.snapshot()


# ---- engine: lapse and betrayal ----------------------------


def test_an_alliance_lapses_once_and_a_stale_lapse_is_ignored() -> None:
    ctx = trio(alliance_chance=1.0)
    a, b, c = neighbours_abc(ctx)
    engine = engine_for(ctx)
    found(engine.state, a=a, b=b, c=c)
    engine._try_alliance("a", 1.0)  # pyright: ignore[reportPrivateUsage]
    lapse = engine.queue[0]
    other = engine.events[-1].actors[1]
    engine._lapse(lapse)  # pyright: ignore[reportPrivateUsage]
    assert engine.events[-1].kind == K.TREATY_BROKEN
    assert engine.events[-1].payload == {"reason": "lapsed"}
    assert not engine.state.alliances
    count = len(engine.events)
    engine._lapse(lapse)  # pyright: ignore[reportPrivateUsage]  # already over: nothing happens
    assert len(engine.events) == count
    # re-sworn later: the old lapse entry must not end the new alliance
    engine.state.apply(make_event(K.ALLIANCE, ("a", other), time=lapse.time + 10.0))
    engine._lapse(lapse)  # pyright: ignore[reportPrivateUsage]
    assert engine.state.alliances


def test_hard_and_undiplomatic_peoples_betray_neighbouring_allies_only_when_land_hungry() -> None:
    peoples = (
        make_people(
            "a", belligerence=1.0, martial=1.0, sociability=0.0, mercantilism=0.0, honor=0.0
        ),
        make_people("b", sociability=0.0, mercantilism=0.0, honor=0.0),
    )
    ctx = make_ctx(
        width=30, height=10, target=40, peoples=peoples, params=SimParams(betrayal_chance=1.0)
    )
    a = next(r for r, ns in enumerate(ctx.regions.neighbors) if ns)
    b = sorted(ctx.regions.neighbors[a])[0]

    def betrayed(crowded: bool, free_land: bool, seed: int = 0) -> bool:
        engine = engine_for(ctx, seed)
        found(engine.state, a=a, b=b)
        engine.state.apply(make_event(K.ALLIANCE, ("a", "b"), time=1.0))
        did = engine._try_betrayal("a", 2.0, crowded, free_land)  # pyright: ignore[reportPrivateUsage]
        if did:
            assert engine.events[-1].kind == K.TREATY_BROKEN
            assert engine.events[-1].payload == {"reason": "betrayal"}
            assert not engine.state.alliances
            assert not engine.state.wars  # betrayal alone does not start the war
        return did

    assert any(betrayed(crowded=True, free_land=False, seed=n) for n in range(20))
    assert not any(betrayed(crowded=False, free_land=False, seed=n) for n in range(20))
    assert not any(betrayed(crowded=True, free_land=True, seed=n) for n in range(20))

    docile = make_ctx(
        width=30,
        height=10,
        target=40,
        peoples=(
            make_people(
                "a", belligerence=0.0, martial=0.0, sociability=1.0, mercantilism=1.0, honor=1.0
            ),
            make_people("b"),
        ),
        params=SimParams(betrayal_chance=1.0),
    )
    engine = engine_for(docile)
    found(engine.state, a=a, b=b)
    engine.state.apply(make_event(K.ALLIANCE, ("a", "b"), time=1.0))
    assert not any(engine._try_betrayal("a", 2.0, True, False) for _ in range(30))  # pyright: ignore[reportPrivateUsage]


# ---- engine: allies join wars ----------------------------


def war_setup(chance: float, seed: int = 0) -> tuple[_Engine, str]:
    """a attacks b; c is b's ally (and so a's enemy by proxy)."""
    peoples = tuple(make_people(pid) for pid in "abcd")
    ctx = make_ctx(
        width=40,
        height=10,
        target=40,
        peoples=peoples,
        params=SimParams(intervention_chance=chance),
    )
    order = [r.id for r in sorted(ctx.regions.regions, key=lambda r: r.centroid[0])]
    engine = engine_for(ctx, seed)
    found(engine.state, a=order[0], b=order[1], c=order[2], d=order[3])
    engine.state.apply(make_event(K.ALLIANCE, ("b", "c"), time=1.0))
    return engine, "c"


def test_allies_of_the_defender_join_the_war_against_the_aggressor() -> None:
    engine, ally = war_setup(1.0)
    engine._declare("a", "b", 2.0, None)  # pyright: ignore[reportPrivateUsage]
    kinds = [(e.actors, e.payload.get("intervention")) for e in engine.events]
    assert (("a", "b"), None) in kinds
    joined = [e for e in engine.events if e.payload.get("intervention")]
    assert [e.actors for e in joined] == [(ally, "a")]
    assert joined[0].payload["on_behalf_of"] == "b"
    assert "join the war" in joined[0].text
    assert engine.state.at_war(ally)
    resolutions = [item for item in engine.queue if item.kind == "resolve"]
    assert {item.war for item in resolutions} == {pair_key("a", "b"), pair_key(ally, "a")}


def test_allies_of_the_aggressor_join_too() -> None:
    engine, _ = war_setup(1.0)
    engine.state.apply(make_event(K.ALLIANCE, ("a", "d"), time=1.5))
    engine._declare("a", "b", 2.0, None)  # pyright: ignore[reportPrivateUsage]
    joined = {
        e.actors: e.payload["on_behalf_of"] for e in engine.events if e.payload.get("intervention")
    }
    assert joined == {("c", "a"): "b", ("d", "b"): "a"}


def test_intervention_chance_zero_means_nobody_joins() -> None:
    engine, _ = war_setup(0.0)
    engine._declare("a", "b", 2.0, None)  # pyright: ignore[reportPrivateUsage]
    assert len(engine.events) == 1


def test_interventions_respect_who_can_actually_join() -> None:
    # an ally already at war with the enemy does not declare again
    engine, ally = war_setup(1.0)
    engine.state.apply(make_event(K.WAR_DECLARED, (ally, "a"), time=1.5))
    engine._declare("a", "b", 2.0, None)  # pyright: ignore[reportPrivateUsage]
    assert len(engine.events) == 1

    # an ally allied to both sides stays neutral
    engine, ally = war_setup(1.0)
    engine.state.apply(make_event(K.ALLIANCE, ("a", ally), time=1.5))
    engine._declare("a", "b", 2.0, None)  # pyright: ignore[reportPrivateUsage]
    joined = [e for e in engine.events if e.payload.get("intervention")]
    assert joined == []

    # a dead ally cannot join (its alliance died with it)
    engine, ally = war_setup(1.0)
    engine.state.apply(make_event(K.EXTINCTION, (ally,), time=1.5))
    engine._declare("a", "b", 2.0, None)  # pyright: ignore[reportPrivateUsage]
    assert len(engine.events) == 1


def test_a_joined_war_gets_no_cascade_of_further_interventions() -> None:
    engine, ally = war_setup(1.0)
    engine.state.apply(make_event(K.ALLIANCE, (ally, "d"), time=1.5))  # d allied to c only
    engine._declare("a", "b", 2.0, None)  # pyright: ignore[reportPrivateUsage]
    joined = [e for e in engine.events if e.payload.get("intervention")]
    assert [e.actors for e in joined] == [(ally, "a")]  # d, c's ally, is not dragged in


def test_distant_allies_fight_but_cannot_teleport_territory() -> None:
    engine, ally = war_setup(1.0)
    engine._declare("a", "b", 2.0, None)  # pyright: ignore[reportPrivateUsage]
    war = pair_key(ally, "a")
    ctx = engine.ctx
    held_by_c = engine.state.regions_of["c"]
    touches = any(ctx.reach[r] & engine.state.regions_of["a"] for r in held_by_c)
    for seed in range(10):
        e2, _ = war_setup(1.0, seed)
        e2._declare("a", "b", 2.0, None)  # pyright: ignore[reportPrivateUsage]
        e2._resolve(_Scheduled(30.0, 99, "resolve", war=war, war_started=2.0))  # pyright: ignore[reportPrivateUsage]
        ended = [e for e in e2.events if e.kind == K.WAR_ENDED and pair_key(*e.actors) == war]
        assert ended
        if not touches:
            assert ended[0].payload["regions_taken"] == []


# ---- whole histories ----------------------------


def run(ctx: SimContext, seed: int, end: float = 1000.0) -> SimResult:
    homes = assign_homes(tuple(ctx.peoples.values()), ctx, random.Random(seed))
    return simulate(ctx, homes, rng=random.Random(seed), start=0.0, end=end)


def test_diplomatic_worlds_form_and_lose_alliances_but_allies_never_fight() -> None:
    peoples = tuple(
        make_people(
            f"p{i}", sociability=0.9, mercantilism=0.9, honor=0.9, belligerence=0.6, martial=0.6
        )
        for i in range(6)
    )
    ctx = make_ctx(width=60, height=40, target=60, peoples=peoples)
    seen = {K.ALLIANCE: 0, K.TREATY_BROKEN: 0}
    joined = 0
    for seed in range(6):
        result = run(ctx, seed)
        check_history(ctx, result, 0.0, 1000.0)
        allied: set[frozenset[str]] = set()
        for e in result.events:
            if e.kind == K.ALLIANCE:
                allied.add(pair_key(*e.actors))
            elif e.kind == K.TREATY_BROKEN:
                allied.discard(pair_key(*e.actors))
            elif e.kind == K.EXTINCTION:
                allied = {k for k in allied if e.actors[0] not in k}
            elif e.kind == K.WAR_DECLARED:
                assert pair_key(*e.actors) not in allied  # no war between current allies
                joined += bool(e.payload.get("intervention"))
            if e.kind in seen:
                seen[e.kind] += 1
    assert seen[K.ALLIANCE] > 10
    assert seen[K.TREATY_BROKEN] > 3
    assert joined > 0


def test_alliances_can_be_switched_off() -> None:
    peoples = tuple(
        make_people(f"p{i}", sociability=0.9, mercantilism=0.9, honor=0.9) for i in range(5)
    )
    ctx = make_ctx(
        width=60, height=40, target=60, peoples=peoples, params=SimParams(alliance_chance=0.0)
    )
    for seed in range(3):
        kinds = {e.kind for e in run(ctx, seed).events}
        assert K.ALLIANCE not in kinds
        assert K.TREATY_BROKEN not in kinds


def test_alliances_make_wars_between_the_same_peoples_less_likely_than_a_hostile_world() -> None:
    def own_wars(alliance_chance: float) -> float:
        peoples = tuple(
            make_people(
                f"p{i}", sociability=0.8, mercantilism=0.8, honor=0.8, belligerence=0.8, martial=0.8
            )
            for i in range(6)
        )
        ctx = make_ctx(
            width=60,
            height=40,
            target=60,
            peoples=peoples,
            params=SimParams(alliance_chance=alliance_chance, betrayal_chance=0.0),
        )
        total = 0
        for seed in range(8):
            total += sum(
                e.kind == K.WAR_DECLARED and not e.payload.get("intervention")
                for e in run(ctx, seed).events
            )
        return total / 8

    assert own_wars(1.0) < own_wars(0.0)


# ---- honor: the only axis behind betrayal and allies answering calls ------------------------


def betrayal_rate(**traits: float) -> float:
    ctx = make_ctx(
        width=30,
        height=10,
        target=40,
        peoples=(make_people("a", **traits), make_people("b")),
        params=SimParams(betrayal_chance=1.0),
    )
    a, b = neighbours_pair(ctx)
    hits = 0
    for seed in range(600):
        engine = engine_for(ctx, seed)
        found(engine.state, a=a, b=b)
        engine.state.apply(make_event(K.ALLIANCE, ("a", "b"), time=1.0))
        hits += engine._try_betrayal("a", 2.0, True, False)  # pyright: ignore[reportPrivateUsage]
    return hits / 600


def test_low_honor_betrays_more_often_and_full_honor_never_does() -> None:
    assert betrayal_rate(honor=1.0) == 0.0
    assert betrayal_rate(honor=0.0) > betrayal_rate(honor=0.5) + 0.1


def test_betrayal_ignores_every_axis_but_honor() -> None:
    others = [f for f in TRAIT_FIELDS if f != "honor"]
    low = betrayal_rate(honor=0.5, **dict.fromkeys(others, 0.0))
    high = betrayal_rate(honor=0.5, **dict.fromkeys(others, 1.0))
    assert low == high


def intervention_rate(honor: float) -> float:
    joined = 0
    for seed in range(600):
        engine, _ = war_setup(0.5, seed)
        engine.ctx.peoples["c"] = make_people("c", honor=honor)
        engine._declare("a", "b", 2.0, None)  # pyright: ignore[reportPrivateUsage]
        joined += any(e.payload.get("intervention") for e in engine.events)
    return joined / 600


def test_honourable_allies_answer_the_call_more_often() -> None:
    assert intervention_rate(1.0) > intervention_rate(0.0) + 0.25  # 0.75 vs 0.25
