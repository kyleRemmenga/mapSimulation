"""Key figures: a gifted ruler (conqueror, prophet, reformer, builder) acts on the world at once
(deeds) and, while the reign lasts, with a small lingering boost. Two layers, tested apart:
deeds follow ``figure_chance``, the boost ``figure_effect``; at 0 each is exactly neutral."""

import random
from typing import Any

import pytest
from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st

from cartulary import lore
from cartulary.model import Event, EventKind, SimParams
from cartulary.sim.engine import (
    _Engine,  # pyright: ignore[reportPrivateUsage]
    simulate,
)
from cartulary.sim.setup import assign_homes
from cartulary.sim.state import InvalidEventError, SimContext, WorldState
from sim_helpers import make_ctx, make_event, make_event_with, make_people, replay
from test_sim_engine import check_history

K = EventKind


def duo(**params: float) -> SimContext:
    """Two peoples side by side, key figures on (``figure_chance`` 1 unless given)."""
    peoples = tuple(make_people(pid, belligerence=0.5, honor=0.5) for pid in "ab")
    values: dict[str, float] = {"figure_chance": 1.0, "figure_effect": 0.5, **params}
    return make_ctx(
        width=20,
        height=10,
        target=40,
        peoples=peoples,
        params=SimParams(**values),  # type: ignore[arg-type]  # (float knobs only in these tests)
        figures=True,
    )


def engine_with_duo(ctx: SimContext) -> _Engine:
    engine = _Engine(ctx, random.Random(0), 0.0, 1000.0)
    order = [r.id for r in sorted(ctx.regions.regions, key=lambda r: r.centroid[0])]
    for pid, region in zip("ab", order, strict=False):
        engine.state.apply(make_event(K.FOUNDING, (pid,), region=region, population=500))
    return engine


def gifted(engine: _Engine, gift: str, renown: float = 0.9) -> None:
    """Make the engine's next coronation roll this gift (the roll itself is tested apart)."""
    engine._roll_gift = lambda reason: (gift, renown)  # type: ignore[method-assign]


def crowned(gift: str, **params: float) -> _Engine:
    engine = engine_with_duo(duo(**params))
    gifted(engine, gift)
    engine._crown("a", 5.0, "heir")  # pyright: ignore[reportPrivateUsage]
    return engine


def figure_event(gift: object, renown: object, pid: str = "a", time: float = 1.0) -> Event:
    figure: dict[str, object] = {"id": "f1", "name": "Doric"}
    if gift is not None:
        figure["gift"] = gift
    if renown is not None:
        figure["renown"] = renown
    return make_event_with(K.SUCCESSION, (pid,), time, {"figure": figure, "reason": "heir"})


# ---- reducer ----------------------------------------------------------------------------------


def test_a_gifted_succession_records_the_gift_and_renown() -> None:
    state = engine_with_duo(duo()).state
    state.apply(figure_event("prophet", 0.75))
    ruler = state.rulers["a"]
    assert (ruler.gift, ruler.renown) == ("prophet", 0.75)
    state.apply(figure_event(None, None, time=2.0))
    assert (state.rulers["a"].gift, state.rulers["a"].renown) == (None, 0.0)  # (an ordinary heir)


@pytest.mark.parametrize(
    ("gift", "renown"),
    [
        ("wizard", 0.8),  # not a gift
        ("conqueror", None),  # a gift needs its renown
        (None, 0.8),  # ...and a renown needs its gift
        ("conqueror", 0.4),
        ("conqueror", 1.01),
        ("conqueror", True),
        ("conqueror", "high"),
    ],
)
def test_a_malformed_key_figure_is_refused(gift: object, renown: object) -> None:
    state = engine_with_duo(duo()).state
    with pytest.raises(InvalidEventError):
        state.apply(figure_event(gift, renown))


def test_rulers_of_shows_the_gift_and_tolerates_junk() -> None:
    deed = make_event_with(
        K.WAR_DECLARED, ("a", "b"), 1.0, {"war_name": "Conqueror's War", "deed": "f1"}
    )
    events = [
        figure_event("conqueror", 0.8),
        deed,
        figure_event("sorcerer", 0.8, time=30.0),
        figure_event("builder", 7, time=40.0),
    ]
    first, junk, junk_renown = lore.rulers_of(events, "a")
    assert (first["gift"], first["renown"]) == ("conqueror", 0.8)
    assert first["deeds"] == ["Led the Conqueror's War"]
    assert (junk["gift"], junk["renown"], junk["deeds"]) == (None, None, [])
    assert junk_renown["gift"] is None


# ---- the roll ---------------------------------------------------------------------------------


def test_the_roll_takes_no_draw_when_figures_are_off() -> None:
    engine = engine_with_duo(duo(figure_chance=0.0))
    before = engine.frng.getstate()
    assert engine._roll_gift("heir") is None  # pyright: ignore[reportPrivateUsage]
    assert engine.frng.getstate() == before


def test_the_roll_gifts_only_heirs_and_usurpers_and_stays_in_range() -> None:
    engine = engine_with_duo(duo(figure_chance=1.0))
    before = engine.frng.getstate()
    assert engine._roll_gift("founding") is None  # pyright: ignore[reportPrivateUsage]
    assert engine._roll_gift("secession") is None  # pyright: ignore[reportPrivateUsage]
    assert engine.frng.getstate() == before  # (no draw for them either)
    seen: set[str] = set()
    for _ in range(80):
        rolled = engine._roll_gift("heir")  # pyright: ignore[reportPrivateUsage]
        assert rolled is not None
        assert rolled[0] in lore.GIFTS
        assert 0.5 <= rolled[1] <= 1.0
        seen.add(rolled[0])
    assert seen == set(lore.GIFTS)


def test_a_coronation_records_the_gift_in_the_succession_payload() -> None:
    engine = crowned("builder", figure_chance=1.0)
    succession = next(e for e in engine.events if e.kind == K.SUCCESSION)
    figure: Any = succession.payload["figure"]
    assert (figure["gift"], figure["renown"]) == ("builder", 0.9)
    assert figure["epithet"] in lore._GIFT_EPITHETS["builder"]  # pyright: ignore[reportPrivateUsage]
    assert "a builder" in succession.text
    assert engine.state.rulers["a"].gift == "builder"


def test_a_pinned_succession_keeps_the_engine_from_crowning_over_it() -> None:
    engine = engine_with_duo(duo(figure_chance=1.0))
    engine.pinned_lore.add((K.SUCCESSION, "a", 5.0))
    engine._crown("a", 5.0, "heir")  # pyright: ignore[reportPrivateUsage]
    assert not [e for e in engine.events if e.kind == K.SUCCESSION]


# ---- deeds ------------------------------------------------------------------------------------


def test_a_conqueror_forces_a_war_on_a_rival() -> None:
    engine = crowned("conqueror")
    war = next(e for e in engine.events if e.kind == K.WAR_DECLARED)
    figure = engine.state.rulers["a"].id
    assert war.actors[0] == "a"
    assert war.payload["cause"] == "key_figure"
    assert war.payload["deed"] == figure
    assert engine.state.at_war("a")
    assert any(item.kind == "resolve" for item in engine.queue)


def test_a_conquerors_war_is_skipped_silently_when_the_reducer_would_refuse() -> None:
    engine = engine_with_duo(duo())
    engine.state.apply(make_event(K.ALLIANCE, ("a", "b"), time=1.0))
    gifted(engine, "conqueror")
    engine._crown("a", 5.0, "heir")  # pyright: ignore[reportPrivateUsage]
    assert not [e for e in engine.events if e.kind == K.WAR_DECLARED]
    assert engine.state.rulers["a"].gift == "conqueror"  # (the figure still reigns)


def test_a_conqueror_does_not_attack_its_suzerain() -> None:
    engine = engine_with_duo(duo(vassal_chance=0.5))
    engine.state.apply(make_event(K.VASSAL, ("b", "a"), time=1.0, action="submit"))
    gifted(engine, "conqueror")
    engine._crown("a", 5.0, "heir")  # pyright: ignore[reportPrivateUsage]
    assert not [e for e in engine.events if e.kind == K.WAR_DECLARED]


def test_a_prophet_founds_a_faith() -> None:
    engine = crowned("prophet")
    faith = next(e for e in engine.events if e.kind == K.FAITH)
    assert (faith.payload["action"], faith.payload["via"]) == ("found", "prophecy")
    assert faith.payload["deed"] == engine.state.rulers["a"].id
    assert engine.state.faith_of["a"] is not None


def test_a_prophet_of_a_faithful_people_breaks_from_its_faith() -> None:
    engine = engine_with_duo(duo())
    engine._new_faith("a", 1.0, "founding")  # pyright: ignore[reportPrivateUsage]
    old = engine.state.faith_of["a"]
    gifted(engine, "prophet")
    engine._crown("a", 5.0, "heir")  # pyright: ignore[reportPrivateUsage]
    schism = [e for e in engine.events if e.kind == K.FAITH][-1]
    assert (schism.payload["action"], schism.payload["via"]) == ("schism", "prophecy")
    assert engine.state.faith_of["a"] != old


def test_a_reformer_reforms_the_faith_or_else_the_culture() -> None:
    engine = engine_with_duo(duo())
    engine._new_faith("a", 1.0, "founding")  # pyright: ignore[reportPrivateUsage]
    engine.frng.random = lambda: 0.0  # type: ignore[method-assign]  # (below the faith's odds)
    gifted(engine, "reformer")
    engine._crown("a", 5.0, "heir")  # pyright: ignore[reportPrivateUsage]
    last = [e for e in engine.events if e.kind == K.FAITH][-1]  # (a holy site may follow it)
    assert (last.kind, last.payload["via"], last.payload["action"]) == (K.FAITH, "reform", "schism")
    assert last.payload["deed"] == engine.state.rulers["a"].id

    other = engine_with_duo(duo())
    other._new_culture("a", 1.0, "founding")  # pyright: ignore[reportPrivateUsage]
    before = other.state.culture_of["a"]
    gifted(other, "reformer")
    other._crown("a", 5.0, "heir")  # pyright: ignore[reportPrivateUsage]
    last = other.events[-1]
    assert (last.kind, last.payload["reason"]) == (K.CULTURE, "reform")
    assert last.payload["deed"] == other.state.rulers["a"].id
    culture: Any = last.payload["culture"]
    assert culture["parent"] == before
    assert other.state.culture_of["a"] == culture["id"]


def test_a_builder_always_raises_a_monument() -> None:
    engine = engine_with_duo(duo())
    engine.frng.random = lambda: 0.999  # type: ignore[method-assign]  # (the ordinary roll fails)
    gifted(engine, "builder")
    engine._crown("a", 5.0, "heir")  # pyright: ignore[reportPrivateUsage]
    place = next(e for e in engine.events if e.kind == K.PLACE)
    place_payload: Any = place.payload["place"]
    assert place_payload["kind"] == "monument"
    assert place.payload["deed"] == engine.state.rulers["a"].id
    assert place.region in engine.state.regions_of["a"]


def test_an_ordinary_ruler_acts_on_nothing() -> None:
    engine = engine_with_duo(duo(figure_chance=0.0))
    engine._crown("a", 5.0, "heir")  # pyright: ignore[reportPrivateUsage]
    assert [e.kind for e in engine.events] == [K.SUCCESSION]


def test_a_dm_crowned_figure_acts_when_the_future_is_resimulated() -> None:
    engine = engine_with_duo(duo())
    crown = figure_event("conqueror", 0.8, time=5.0)
    engine.state.apply(crown)
    engine._after_forced(crown)  # pyright: ignore[reportPrivateUsage]
    war = next(e for e in engine.events if e.kind == K.WAR_DECLARED)
    assert war.payload["deed"] == "f1"
    off = engine_with_duo(duo(figure_chance=0.0))
    off.state.apply(crown)
    off._after_forced(crown)  # pyright: ignore[reportPrivateUsage]
    assert [
        e for e in off.events if e.kind == K.WAR_DECLARED
    ]  # (an order is a fact: acts at chance 0)


# ---- the lingering boost ----------------------------------------------------------------------


def test_the_boost_is_exactly_neutral_when_off_or_for_the_wrong_gift() -> None:
    off = engine_with_duo(duo(figure_effect=0.0))
    off.state.apply(figure_event("conqueror", 1.0))
    assert off._gift_factor("a", "conqueror") == 1.0  # pyright: ignore[reportPrivateUsage]
    on = engine_with_duo(duo(figure_effect=0.5))
    on.state.apply(figure_event("conqueror", 0.8))
    assert on._gift_factor("a", "conqueror") == pytest.approx(1.4)  # pyright: ignore[reportPrivateUsage]
    assert on._gift_factor("a", "builder") == 1.0  # pyright: ignore[reportPrivateUsage]
    assert on._gift_factor("b", "conqueror") == 1.0  # pyright: ignore[reportPrivateUsage]


def test_a_conquerors_strength_grows_while_the_reign_lasts_and_then_returns() -> None:
    engine = engine_with_duo(duo(figure_effect=0.5))
    plain = engine._strength("a", 1.0, defending=False)  # pyright: ignore[reportPrivateUsage]
    engine.state.apply(figure_event("conqueror", 0.8))
    boosted = engine._strength("a", 1.0, defending=False)  # pyright: ignore[reportPrivateUsage]
    assert boosted == pytest.approx(1.4 * plain)
    engine.state.apply(figure_event(None, None, time=2.0))
    assert engine._strength("a", 1.0, defending=False) == pytest.approx(plain)  # pyright: ignore[reportPrivateUsage]


def test_a_builder_holds_a_larger_realm_together() -> None:
    peoples = (make_people("a"),)
    probe = make_ctx(width=20, height=10, target=20, peoples=peoples)
    total = len(probe.regions.regions)
    held = max(4, total // 2)
    # (overextension is 2.1 for an ordinary ruler, below 1 for a builder of full renown at effect 1)
    params = SimParams(
        split_chance=1.0,
        cohesion_share=held / total / 2.1,
        figure_chance=0.0,
        figure_effect=1.0,
    )
    ctx = make_ctx(
        width=20, height=10, target=20, peoples=peoples, params=params, splits=True, figures=True
    )

    def split_happens(*, builder: bool) -> bool:
        engine = _Engine(ctx, random.Random(0), 0.0, 1000.0)
        engine.state.apply(make_event(K.FOUNDING, ("a",), region=0, population=500))
        for r in range(1, held):
            engine.state.apply(make_event(K.EXPANSION, ("a",), time=0.1, region=r))
        if builder:
            engine.state.apply(figure_event("builder", 1.0, pid="a", time=0.2))
        return engine._try_split("a", 1.0)  # pyright: ignore[reportPrivateUsage]

    assert split_happens(builder=False)
    assert not split_happens(builder=True)


# ---- the whole history ------------------------------------------------------------------------


def run(seed: int, **params: float) -> tuple[SimContext, Any]:
    peoples = tuple(
        make_people(f"p{i}", belligerence=0.3 + 0.1 * i, martial=0.3 + 0.1 * i) for i in range(5)
    )
    ctx = make_ctx(
        width=40,
        height=30,
        target=40,
        peoples=peoples,
        disasters=True,
        splits=True,
        vassals=True,
        figures=True,
        params=SimParams(**params),  # type: ignore[arg-type]
        map_seed=seed % 7,
    )
    homes = assign_homes(peoples, ctx, random.Random(seed))
    return ctx, simulate(ctx, homes, rng=random.Random(seed), start=0.0, end=600.0)


def test_figures_appear_and_act_in_a_whole_history() -> None:
    _, result = run(3, figure_chance=0.3, figure_effect=0.3)
    gifts = {
        e.payload["figure"]["gift"]  # type: ignore[index]
        for e in result.events
        if e.kind == K.SUCCESSION and "gift" in e.payload["figure"]  # type: ignore[operator]
    }
    assert len(gifts) >= 3
    assert any(e.payload.get("deed") for e in result.events)


def test_with_figures_off_no_ruler_is_gifted() -> None:
    _, result = run(3, figure_chance=0.0, figure_effect=0.0)
    assert not any(
        "gift" in e.payload["figure"]  # type: ignore[operator]
        for e in result.events
        if e.kind == K.SUCCESSION
    )
    assert not any("deed" in e.payload for e in result.events)


@settings(max_examples=12, deadline=None, suppress_health_check=[HealthCheck.too_slow])
@given(
    seed=st.integers(0, 10_000),
    chance=st.floats(0.05, 1.0),
    effect=st.floats(0.0, 1.0),
)
def test_a_history_with_key_figures_replays_to_the_same_world(
    seed: int, chance: float, effect: float
) -> None:
    ctx, result = run(seed, figure_chance=chance, figure_effect=effect)
    check_history(ctx, result, 0.0, 600.0)
    state: WorldState = replay(ctx, result.events, 0.0)
    for pid, ruler in state.rulers.items():
        assert (ruler.gift is None) == (ruler.renown == 0.0), pid
        assert ruler.gift is None or 0.5 <= ruler.renown <= 1.0


def test_a_world_without_wars_has_no_conquerors_war() -> None:
    engine = crowned("conqueror", war_chance=0.0)
    assert not [e for e in engine.events if e.kind == K.WAR_DECLARED]


# ---- places named for a key figure -------------------------------------------------------------


def reigning(figure: bool) -> _Engine:
    engine = engine_with_duo(duo())
    engine.frng.random = lambda: 0.0  # type: ignore[method-assign]  # (the settlement roll passes)
    engine.state.apply(figure_event("builder" if figure else None, 0.9 if figure else None))
    return engine


def test_a_key_figures_settlement_may_bear_their_name() -> None:
    named = 0
    for seed in range(60):
        engine = reigning(True)
        engine.lrng = random.Random(seed)
        region = min(engine.state.regions_of["a"])
        engine._maybe_settlement("a", region, 2.0, by_sea=False)  # pyright: ignore[reportPrivateUsage]
        (event,) = [e for e in engine.events if e.kind == K.PLACE]
        place: Any = event.payload["place"]
        if place["name"].startswith("Doric"):
            named += 1
            assert place["kind"] in lore.SETTLEMENT_KINDS
            assert event.payload["deed"] == "f1"
            assert event.text.endswith("named for Doric.")
            deeds = lore.rulers_of([figure_event("builder", 0.9), *engine.events], "a")
            assert any(f"Founded {place['name']}" in d for r in deeds for d in r["deeds"])  # type: ignore[attr-defined]
        else:
            assert "deed" not in event.payload
    assert 0 < named < 60


def test_an_ordinary_ruler_names_no_settlement_for_themselves() -> None:
    engine = reigning(False)
    region = min(engine.state.regions_of["a"])
    engine._maybe_settlement("a", region, 2.0, by_sea=False)  # pyright: ignore[reportPrivateUsage]
    (event,) = [e for e in engine.events if e.kind == K.PLACE]
    assert "deed" not in event.payload
    assert "named for" not in event.text


def test_naming_settlements_after_figures_never_changes_a_decision(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from cartulary.sim import engine

    def decisions(share: float) -> list[tuple[str, float, tuple[str, ...]]]:
        monkeypatch.setattr(engine, "_NAMESAKE", share)
        _, result = run(5, figure_chance=0.5, figure_effect=0.3)
        # (places and regional cultures are pure lore: a shifted lore stream may add or drop one)
        return [
            (e.kind.value, e.time, e.actors)
            for e in result.events
            if e.kind != K.PLACE and not (e.kind == K.CULTURE and e.region is not None)
        ]

    assert decisions(0.0) == decisions(1.0)


@pytest.mark.parametrize("gift", ["conqueror", "prophet", "reformer", "builder"])
def test_the_namesake_roll_decides_and_repeats_differ(gift: str) -> None:
    def settle(roll: float, times: int = 1) -> list[str]:
        engine = reigning(True)
        engine.state.apply(figure_event(gift, 0.9, time=1.5))
        engine.lrng.random = lambda: roll  # type: ignore[method-assign]
        region = min(engine.state.regions_of["a"])
        for t in range(times):
            engine._maybe_settlement("a", region, 2.0 + t, by_sea=False)  # pyright: ignore[reportPrivateUsage]
        return [e.payload["place"]["name"] for e in engine.events if e.kind == K.PLACE]  # type: ignore[index]

    (named,) = settle(0.0)
    assert named.startswith("Doric")
    (plain,) = settle(0.99)
    assert not plain.startswith("Doric")
    first, second = settle(0.0, 2)
    assert first != second  # (a repeat is told apart: another suffix, or an ordinal)


def test_a_prophets_holy_site_and_a_new_capital_may_bear_their_name() -> None:
    engine = reigning(True)
    engine.lrng.random = lambda: 0.0  # type: ignore[method-assign]  # (the namesake roll passes)
    seat = min(engine.state.regions_of["a"])
    engine._new_place("a", seat, 1.5, "capital")  # pyright: ignore[reportPrivateUsage]
    engine._new_faith("a", 2.0, "prophecy", deed="f1")  # pyright: ignore[reportPrivateUsage]
    sites = [
        e
        for e in engine.events
        if e.kind == K.PLACE and e.payload["place"]["kind"] == "holy_site"  # type: ignore[index]
    ]
    assert len(sites) == 1
    place: Any = sites[0].payload["place"]
    assert place["name"].startswith("Doric's ")
    assert sites[0].payload["deed"] == "f1"
    assert sites[0].text.endswith("named for Doric.")

    capital = next(p for p in engine.state.places.values() if p.kind == "capital")
    engine._fall(capital, 3.0, "war")  # pyright: ignore[reportPrivateUsage]
    engine._reseat("a", 3.0)  # pyright: ignore[reportPrivateUsage]
    moved = [e for e in engine.events if e.payload.get("reason") == "relocation"]
    assert moved
    assert moved[0].payload["place"]["name"].startswith("Doric")  # type: ignore[index]
    assert moved[0].text.endswith("named for Doric.")
    assert moved[0].payload["deed"] == "f1"


def test_a_holy_site_without_a_figures_deed_is_not_named_for_the_ruler() -> None:
    engine = reigning(True)
    engine.lrng.random = lambda: 0.0  # type: ignore[method-assign]
    engine._new_faith("a", 2.0, "founding")  # pyright: ignore[reportPrivateUsage]
    sites = [
        e
        for e in engine.events
        if e.kind == K.PLACE and e.payload["place"]["kind"] == "holy_site"  # type: ignore[index]
    ]
    assert len(sites) == 1
    assert "deed" not in sites[0].payload
    assert "named for" not in sites[0].text
