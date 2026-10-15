"""Trade routes: reducer rules, capacity effect, and engine behavior."""

import random

import pytest

from mapsimulation.model import EventKind, SimParams
from mapsimulation.sim.engine import SimResult, _Engine, simulate  # pyright: ignore[reportPrivateUsage]
from mapsimulation.sim.setup import assign_homes
from mapsimulation.sim.state import (
    TRADE_ROUTE_CAP,
    InvalidEventError,
    SimContext,
    WorldState,
    pair_key,
)
from sim_helpers import make_ctx, make_event, make_event_with, make_people
from test_sim_engine import check_history

K = EventKind


def ctx_for(ids: str = "abcde", /, **params: float) -> SimContext:
    peoples = tuple(make_people(pid, sociability=1.0, mercantilism=1.0, honor=1.0) for pid in ids)
    return make_ctx(width=40, height=10, target=40, peoples=peoples, params=SimParams(**params))  # type: ignore[arg-type]


def found_all(state: WorldState, ids: str = "abcde") -> None:
    for i, pid in enumerate(ids):
        state.apply(make_event(K.FOUNDING, (pid,), region=i, population=500))


def fresh(**params: float) -> WorldState:
    state = WorldState(ctx_for(**params), 0.0)
    found_all(state)
    return state


def open_route(state: WorldState, a: str, b: str, time: float = 1.0) -> None:
    state.apply(make_event(K.TRADE, (a, b), time=time, action="open"))


# ---- reducer ----------------------------


def test_routes_open_and_close() -> None:
    state = fresh()
    open_route(state, "a", "b", 3.0)
    assert state.trade == {pair_key("a", "b"): 3.0}
    assert state.trade_partners("a") == ["b"]
    assert state.trade_partners("c") == []
    state.apply(make_event(K.TRADE, ("b", "a"), time=4.0, action="close", reason="lapsed"))
    assert not state.trade


@pytest.mark.parametrize(
    ("payload", "setup", "match"),
    [
        ({}, "none", "action must be"),
        ({"action": "pause"}, "none", "action must be"),
        ({"action": 1}, "none", "action must be"),
        ({"action": "open", "reason": 5}, "none", "reason must be text"),
        ({"action": "open"}, "war", "at war and cannot trade"),
        ({"action": "open"}, "trading", "already trade"),
        ({"action": "close"}, "none", "do not trade"),
    ],
)
def test_trade_validation(payload: dict[str, object], setup: str, match: str) -> None:
    state = fresh()
    if setup == "war":
        state.apply(make_event(K.WAR_DECLARED, ("a", "b"), time=1.0))
    if setup == "trading":
        open_route(state, "a", "b")
    before = state.snapshot()
    with pytest.raises(InvalidEventError, match=match):
        state.apply(make_event_with(K.TRADE, ("a", "b"), 2.0, payload))
    assert state.snapshot() == before


def test_trade_needs_two_living_known_peoples() -> None:
    state = fresh()
    with pytest.raises(InvalidEventError, match="exactly 2"):
        state.apply(make_event(K.TRADE, ("a",), time=1.0, action="open"))
    with pytest.raises(InvalidEventError, match="not a living"):
        state.apply(make_event(K.TRADE, ("a", "ghost"), time=1.0, action="open"))
    state.apply(make_event(K.EXTINCTION, ("b",), time=1.0))
    with pytest.raises(InvalidEventError, match="not a living"):
        state.apply(make_event(K.TRADE, ("a", "b"), time=2.0, action="open"))


def test_trading_peoples_cannot_go_to_war_until_the_route_closes() -> None:
    state = fresh()
    open_route(state, "a", "b")
    with pytest.raises(InvalidEventError, match="close the route first"):
        state.apply(make_event(K.WAR_DECLARED, ("a", "b"), time=2.0))
    state.apply(make_event(K.TRADE, ("a", "b"), time=2.0, action="close", reason="war"))
    state.apply(make_event(K.WAR_DECLARED, ("a", "b"), time=2.0))
    assert state.at_war("a")


def test_routes_add_capacity_up_to_the_cap() -> None:
    state = fresh(trade_bonus=0.1)
    base = state.capacity_of("a")
    gains: list[float] = []
    for partner in "bcde":
        open_route(state, "a", partner)
        gains.append(state.capacity_of("a") / base)
    assert gains == pytest.approx([1.1, 1.2, 1.3, 1.3])  # the fourth route adds nothing
    assert TRADE_ROUTE_CAP == 3


def test_opening_a_route_commits_growth_at_the_old_capacity() -> None:
    state = fresh(trade_bonus=0.5)
    plain = state.copy()
    before = state.population_at("a", 20.0)
    state.apply(make_event(K.TRADE, ("a", "b"), time=20.0, action="open"))
    assert state.peoples["a"].population == pytest.approx(before)  # no jump at the moment of change
    assert state.peoples["a"].as_of == 20.0
    assert state.population_at("a", 400.0) > plain.population_at("a", 400.0)  # then it grows more


def test_closing_a_route_commits_growth_at_the_route_capacity() -> None:
    state = fresh(trade_bonus=0.5)
    open_route(state, "a", "b", 1.0)
    expected = state.population_at("a", 60.0)
    state.apply(make_event(K.TRADE, ("a", "b"), time=60.0, action="close"))
    assert state.peoples["a"].population == pytest.approx(expected)
    assert state.peoples["b"].as_of == 60.0


def test_extinction_closes_routes_and_commits_the_partner_first() -> None:
    state = fresh(trade_bonus=0.5)
    open_route(state, "a", "b", 1.0)
    open_route(state, "b", "c", 1.0)
    expected = state.population_at("b", 80.0)  # grown with two routes' worth of capacity
    state.apply(make_event(K.EXTINCTION, ("a",), time=80.0))
    assert set(state.trade) == {pair_key("b", "c")}
    assert state.peoples["b"].population == pytest.approx(expected)
    assert state.peoples["b"].as_of == 80.0


def test_trade_survives_copy_and_snapshots() -> None:
    state = fresh()
    before = state.snapshot()
    open_route(state, "a", "b")
    assert state.snapshot() != before
    clone = state.copy()
    clone.apply(make_event(K.TRADE, ("a", "b"), time=2.0, action="close"))
    assert state.trade
    assert not clone.trade


# ---- engine ----------------------------


def engine_for(ctx: SimContext, seed: int = 0) -> _Engine:
    return _Engine(ctx, random.Random(seed), 0.0, 1000.0)


def adjacent_regions(ctx: SimContext, count: int) -> list[int]:
    """A connected run of ``count`` regions, so every consecutive pair borders."""
    start = next(r for r, ns in enumerate(ctx.regions.neighbors) if ns)
    chain = [start]
    while len(chain) < count:
        nxt = next(n for n in sorted(ctx.regions.neighbors[chain[-1]]) if n not in chain)
        chain.append(nxt)
    return chain


def engine_with_chain(ids: str = "abc", /, **params: float) -> tuple[_Engine, list[int]]:
    ctx = ctx_for(ids, **params)
    chain = adjacent_regions(ctx, len(ids))
    engine = engine_for(ctx)
    for pid, region in zip(ids, chain, strict=True):
        engine.state.apply(make_event(K.FOUNDING, (pid,), region=region, population=500))
    return engine, chain


def test_neighbours_open_routes_and_schedule_their_lapse() -> None:
    engine, _ = engine_with_chain("ab", trade_chance=1.0)
    assert engine._try_trade("a", 1.0)  # pyright: ignore[reportPrivateUsage]
    (event,) = engine.events
    assert event.kind == K.TRADE
    assert event.payload == {"action": "open"}
    assert "trade route" in event.text
    assert [item.kind for item in engine.queue] == ["trade_lapse"]


def test_no_route_without_contact_or_against_the_rules() -> None:
    ctx = ctx_for("ab", trade_chance=1.0)
    ends = sorted(ctx.regions.regions, key=lambda r: r.centroid[0])
    far = engine_for(ctx)
    far.state.apply(make_event(K.FOUNDING, ("a",), region=ends[0].id, population=500))
    far.state.apply(make_event(K.FOUNDING, ("b",), region=ends[-1].id, population=500))
    assert not far._try_trade("a", 1.0)  # pyright: ignore[reportPrivateUsage]  # no contact

    for prepare in (
        make_event(K.WAR_DECLARED, ("a", "b"), time=0.5),
        make_event(K.TRADE, ("a", "b"), time=0.5, action="open"),
    ):
        engine, _ = engine_with_chain("ab", trade_chance=1.0)
        engine.state.apply(prepare)
        assert not engine._try_trade("a", 1.0)  # pyright: ignore[reportPrivateUsage]


def test_a_people_at_the_route_cap_opens_no_more_and_neither_does_its_partner() -> None:
    ctx = ctx_for("abcde", trade_chance=1.0)
    hub = next(r for r, ns in enumerate(ctx.regions.neighbors) if len(ns) >= 4)
    around = sorted(ctx.regions.neighbors[hub])[:4]
    engine = engine_for(ctx)
    for pid, region in zip("abcde", [hub, *around], strict=True):
        engine.state.apply(make_event(K.FOUNDING, (pid,), region=region, population=500))
    for partner in "bcd":
        engine.state.apply(make_event(K.TRADE, ("a", partner), time=1.0, action="open"))
    assert not engine._try_trade("a", 2.0)  # pyright: ignore[reportPrivateUsage]  # a is at the cap
    # e is free, but its only neighbour a is capped, so it cannot trade with a either
    assert not engine._try_trade("e", 2.0) or engine.events[-1].actors != ("e", "a")  # pyright: ignore[reportPrivateUsage]


def test_allies_are_preferred_trade_partners() -> None:
    picks = {"b": 0, "c": 0}
    for seed in range(600):
        ctx = ctx_for("abc", trade_chance=1.0)
        hub = next(r for r, ns in enumerate(ctx.regions.neighbors) if len(ns) >= 2)
        b, c = sorted(ctx.regions.neighbors[hub])[:2]
        engine = engine_for(ctx, seed)
        for pid, region in (("a", hub), ("b", b), ("c", c)):
            engine.state.apply(make_event(K.FOUNDING, (pid,), region=region, population=500))
        engine.state.apply(make_event(K.ALLIANCE, ("a", "c"), time=0.5))
        if engine._try_trade("a", 1.0):  # pyright: ignore[reportPrivateUsage]
            picks[engine.events[-1].actors[1]] += 1
    assert picks["c"] > 1.5 * picks["b"]  # weight 2 : 1 -> about 2x


def test_trade_chance_scales_with_mercantilism_alone() -> None:
    def rate(diplomacy: float) -> float:
        ctx = make_ctx(
            width=40,
            height=10,
            target=40,
            peoples=(
                # only mercantilism may matter: the other axes are held at the opposite value
                make_people(
                    "a", mercantilism=diplomacy, sociability=1 - diplomacy, honor=1 - diplomacy
                ),
                make_people(
                    "b", mercantilism=diplomacy, sociability=1 - diplomacy, honor=1 - diplomacy
                ),
            ),
            params=SimParams(trade_chance=0.5),
        )
        chain = adjacent_regions(ctx, 2)
        hits = 0
        for seed in range(1500):
            engine = engine_for(ctx, seed)
            for pid, region in zip("ab", chain, strict=True):
                engine.state.apply(make_event(K.FOUNDING, (pid,), region=region, population=500))
            hits += engine._try_trade("a", 1.0)  # pyright: ignore[reportPrivateUsage]
        return hits / 1500

    assert rate(0.0) == 0.0
    assert 0.2 < rate(0.5) < 0.3  # 0.5 * 0.5
    assert 0.44 < rate(1.0) < 0.56  # 0.5 * 1.0


def test_a_route_lapses_once_and_a_stale_lapse_is_ignored() -> None:
    engine, _ = engine_with_chain("ab", trade_chance=1.0)
    engine._try_trade("a", 1.0)  # pyright: ignore[reportPrivateUsage]
    lapse = engine.queue[0]
    engine._trade_lapse(lapse)  # pyright: ignore[reportPrivateUsage]
    closing = engine.events[-1]
    assert closing.payload == {"action": "close", "reason": "lapsed"}
    assert not engine.state.trade
    count = len(engine.events)
    engine._trade_lapse(lapse)  # pyright: ignore[reportPrivateUsage]
    assert len(engine.events) == count
    engine.state.apply(make_event(K.TRADE, ("a", "b"), time=lapse.time + 5, action="open"))
    engine._trade_lapse(lapse)  # pyright: ignore[reportPrivateUsage]  # the new route is not its
    assert engine.state.trade


def test_a_route_lasts_at_least_a_year_even_on_a_tiny_draw(monkeypatch: pytest.MonkeyPatch) -> None:
    engine, _ = engine_with_chain("ab", trade_chance=1.0)

    def no_wait(rate: float) -> float:
        return 0.0

    monkeypatch.setattr(engine.rng, "expovariate", no_wait)
    assert engine._try_trade("a", 5.0)  # pyright: ignore[reportPrivateUsage]
    assert engine.queue[0].time == 6.0


def test_war_closes_the_route_first_with_its_own_event() -> None:
    engine, _ = engine_with_chain("ab", trade_chance=1.0)
    engine.state.apply(make_event(K.TRADE, ("a", "b"), time=0.5, action="open"))
    engine._declare("a", "b", 2.0, None)  # pyright: ignore[reportPrivateUsage]
    assert [(e.kind, e.payload.get("reason")) for e in engine.events] == [
        (K.TRADE, "war"),
        (K.WAR_DECLARED, None),
    ]
    assert engine.events[0].time == engine.events[1].time
    assert "war breaks out" in engine.events[0].text
    assert not engine.state.trade


def test_allies_joining_a_war_close_their_routes_with_the_enemy() -> None:
    engine, _ = engine_with_chain("abc", intervention_chance=1.0)
    engine.state.apply(make_event(K.ALLIANCE, ("b", "c"), time=0.5))
    engine.state.apply(make_event(K.TRADE, ("a", "c"), time=0.6, action="open"))
    engine._declare("a", "b", 2.0, None)  # pyright: ignore[reportPrivateUsage]
    kinds = [(e.kind, e.actors) for e in engine.events]
    assert (K.TRADE, ("a", "c")) in kinds
    assert kinds.index((K.TRADE, ("a", "c"))) < kinds.index((K.WAR_DECLARED, ("c", "a")))
    assert not engine.state.trade


# ---- whole histories ----------------------------


def run(ctx: SimContext, seed: int, end: float = 1000.0) -> SimResult:
    homes = assign_homes(tuple(ctx.peoples.values()), ctx, random.Random(seed))
    return simulate(ctx, homes, rng=random.Random(seed), start=0.0, end=end)


def test_trading_worlds_keep_every_invariant() -> None:
    peoples = tuple(
        make_people(
            f"p{i}", sociability=0.8, mercantilism=0.8, honor=0.8, belligerence=0.6, martial=0.6
        )
        for i in range(6)
    )
    ctx = make_ctx(width=60, height=40, target=60, peoples=peoples)
    opened = closed_by_war = lapsed = 0
    for seed in range(6):
        result = run(ctx, seed)
        check_history(ctx, result, 0.0, 1000.0)
        for e in result.events:
            if e.kind != K.TRADE:
                continue
            if e.payload["action"] == "open":
                opened += 1
            elif e.payload.get("reason") == "war":
                closed_by_war += 1
            else:
                lapsed += 1
    assert opened > 10
    assert closed_by_war > 0
    assert lapsed > 0


def test_trade_can_be_switched_off() -> None:
    peoples = tuple(
        make_people(f"p{i}", sociability=0.9, mercantilism=0.9, honor=0.9) for i in range(5)
    )
    ctx = make_ctx(
        width=60, height=40, target=60, peoples=peoples, params=SimParams(trade_chance=0.0)
    )
    for seed in range(3):
        assert K.TRADE not in {e.kind for e in run(ctx, seed).events}


def test_trade_makes_peoples_bigger() -> None:
    def mean_population(trade_chance: float) -> float:
        peoples = tuple(
            make_people(
                f"p{i}", sociability=1.0, mercantilism=1.0, honor=1.0, belligerence=0.0, martial=0.0
            )
            for i in range(4)
        )
        ctx = make_ctx(
            width=50,
            height=30,
            target=60,
            peoples=peoples,
            params=SimParams(trade_chance=trade_chance, trade_bonus=0.3),
        )
        total = 0.0
        for seed in range(5):
            result = run(ctx, seed, end=500.0)
            total += sum(result.state.population_at(p, 500.0) for p in result.state.living())
        return total / 5

    assert mean_population(1.0) > 1.1 * mean_population(0.0)
