"""Faiths: the faith event, bond, how faiths arise and spread, and their light effect."""

import random
from dataclasses import replace

import pytest
from pydantic import JsonValue

from mapsimulation import lore
from mapsimulation.model import Event, EventKind, SimParams
from mapsimulation.sim.engine import SimResult, _Engine, simulate  # pyright: ignore[reportPrivateUsage]
from mapsimulation.sim.setup import assign_homes
from mapsimulation.sim.state import InvalidEventError, SimContext, WorldState
from sim_helpers import make_ctx, make_event, make_event_with, make_people
from test_sim_hardening import decisions_digest, digest

K = EventKind


def founded(params: SimParams | None = None) -> WorldState:
    ctx = make_ctx(
        width=30, height=10, target=30, peoples=tuple(make_people(p) for p in "abcd"), params=params
    )
    state = WorldState(ctx, 0.0)
    for i, pid in enumerate("abcd"):
        state.apply(make_event(K.FOUNDING, (pid,), region=i, population=100))
    return state


def found(
    pid: str,
    ident: str,
    via: str = "founding",
    *,
    name: str | None = None,
    time: float = 0.5,
    tenets: list[str] | None = None,
) -> Event:
    faith: dict[str, JsonValue] = {"id": ident, "name": name or ident.title()}
    if tenets is not None:
        faith["tenets"] = list(tenets)
    return make_event_with(K.FAITH, (pid,), time, {"action": "found", "via": via, "faith": faith})


def schism(pid: str, ident: str, parent: str, via: str = "heresy", *, time: float = 0.5) -> Event:
    faith: dict[str, JsonValue] = {"id": ident, "name": ident.title(), "parent": parent}
    return make_event_with(K.FAITH, (pid,), time, {"action": "schism", "via": via, "faith": faith})


def adopt(pid: str, ident: str, via: str = "trade", *, time: float = 0.5) -> Event:
    return make_event_with(
        K.FAITH, (pid,), time, {"action": "adopt", "via": via, "faith": {"id": ident}}
    )


def forsake(pid: str, *, time: float = 0.5) -> Event:
    return make_event_with(K.FAITH, (pid,), time, {"action": "forsake", "via": "reform"})


def body(e: Event) -> dict[str, JsonValue]:
    faith = e.payload["faith"]
    assert isinstance(faith, dict)
    return faith


# ---- the reducer ------------------------------------------------------------------------------


def test_found_adopt_schism_and_forsake_change_a_peoples_faith() -> None:
    state = founded()
    state.apply(found("a", "f1", tenets=["idols are never carved"]))
    assert state.faith_of == {"a": "f1"}
    assert state.faiths["f1"].tenets == ("idols are never carved",)
    state.apply(adopt("b", "f1", time=1.0))
    assert state.faith_of == {"a": "f1", "b": "f1"}
    state.apply(schism("b", "f2", "f1", time=2.0))
    assert state.faith_of["b"] == "f2"
    assert state.faiths["f2"].parent == "f1"
    assert state.faith_of["a"] == "f1"  # a is not moved by b's schism
    state.apply(forsake("a", time=3.0))
    assert "a" not in state.faith_of
    assert "f1" in state.faiths  # the faith itself is history, and stays defined
    state.apply(adopt("a", "f2", "conquest", time=4.0))  # (and a may take up another later)
    assert state.faith_of["a"] == "f2"


@pytest.mark.parametrize(
    "bad",
    [
        {"action": "pray", "via": "founding", "faith": {"id": "f", "name": "X"}},
        {"action": "found", "via": "magic", "faith": {"id": "f", "name": "X"}},
        {"action": "found", "faith": {"id": "f", "name": "X"}},
        {"action": "found", "via": "founding"},
        {"action": "found", "via": "founding", "faith": None},
        {"action": "found", "via": "founding", "faith": {"id": "bad id", "name": "X"}},
        {"action": "found", "via": "founding", "faith": {"id": 5, "name": "X"}},
        {"action": "found", "via": "founding", "faith": {"id": "f"}},
        {"action": "found", "via": "founding", "faith": {"id": "f", "name": "N" * 500}},
        {"action": "found", "via": "founding", "faith": {"id": "f", "name": "X", "parent": "p"}},
        {"action": "found", "via": "founding", "faith": {"id": "f", "name": "X", "tenets": "x"}},
        {"action": "found", "via": "founding", "faith": {"id": "f", "name": "X", "tenets": [5]}},
        {
            "action": "found",
            "via": "founding",
            "faith": {"id": "f", "name": "X", "tenets": ["x"] * 7},
        },
        {"action": "schism", "via": "heresy", "faith": {"id": "f", "name": "X"}},
        {"action": "schism", "via": "heresy", "faith": {"id": "f", "name": "X", "parent": "nope"}},
        {"action": "schism", "via": "heresy", "faith": {"id": "f", "name": "X", "parent": []}},
        {"action": "schism", "via": "heresy", "faith": {"id": "f", "name": "X", "parent": {}}},
        {"action": "adopt", "via": "trade", "faith": {"id": "nope"}},
        {"action": "adopt", "via": "trade", "faith": {"id": []}},
        {"action": "forsake", "via": "reform"},  # (a has no faith yet)
    ],
)
def test_a_malformed_faith_event_is_rejected_and_changes_nothing(bad: dict[str, object]) -> None:
    state = founded()
    before = state.snapshot()
    with pytest.raises(InvalidEventError):
        state.apply(make_event_with(K.FAITH, ("a",), 1.0, bad))
    assert state.snapshot() == before


def test_a_faith_id_can_be_defined_only_once() -> None:
    state = founded()
    state.apply(found("a", "f1"))
    with pytest.raises(InvalidEventError, match="already exists"):
        state.apply(found("b", "f1", time=1.0))
    assert state.faith_of == {"a": "f1"}


def test_only_a_living_people_has_a_faith_and_death_clears_it() -> None:
    state = founded()
    with pytest.raises(InvalidEventError, match="not a living people"):
        state.apply(found("zzz", "f1"))
    state.apply(found("a", "f1"))
    state.apply(make_event(K.EXTINCTION, ("a",), time=2.0))
    assert "a" not in state.faith_of
    assert "f1" in state.faiths
    with pytest.raises(InvalidEventError):
        state.apply(adopt("a", "f1", time=3.0))


def test_a_faith_event_names_exactly_one_people() -> None:
    state = founded()
    event = make_event_with(
        K.FAITH,
        ("a", "b"),
        1.0,
        {"action": "found", "via": "founding", "faith": {"id": "f", "name": "X"}},
    )
    with pytest.raises(InvalidEventError):
        state.apply(event)


def test_faith_state_is_copied_and_shows_in_snapshots() -> None:
    state = founded()
    state.apply(found("a", "f1"))
    clone = state.copy()
    clone.apply(found("b", "f2"))
    assert "b" not in state.faith_of
    assert "f2" not in state.faiths
    assert clone.snapshot() != state.snapshot()
    again = founded()
    again.apply(found("a", "f1"))
    assert again.snapshot() == state.snapshot()


# ---- bond -------------------------------------------------------------------------------------


def bond_world() -> WorldState:
    state = founded()
    state.apply(found("a", "root"))
    state.apply(adopt("b", "root", time=1.0))  # b shares a's faith
    state.apply(schism("c", "heresy", "root", time=1.0))  # c follows a heresy of it
    state.apply(found("d", "other", time=1.0))  # d follows an unrelated faith
    return state


def test_bond_is_one_for_a_shared_faith_minus_one_for_a_heresy_and_half_for_strangers() -> None:
    state = bond_world()
    assert state.bond("a", "b") == 1.0
    assert state.bond("a", "c") == -1.0  # a faith and its heresy
    assert state.bond("c", "a") == -1.0
    assert state.bond("a", "d") == -0.5
    assert state.bond("c", "d") == -0.5


def test_two_heresies_of_one_faith_are_rivals_too() -> None:
    state = bond_world()
    state.apply(schism("b", "heresy2", "root", time=2.0))
    assert state.bond("b", "c") == -1.0  # siblings: both split from root
    assert state.faith_lineage("heresy2") == ["root", "heresy2"]


def test_bond_is_zero_when_either_people_has_no_faith_and_symmetric_otherwise() -> None:
    state = founded()
    state.apply(found("a", "f1"))
    assert state.bond("a", "b") == 0.0
    assert state.bond("b", "c") == 0.0
    state = bond_world()
    for x in "abcd":
        assert state.bond(x, x) == 1.0
        for y in "abcd":
            assert state.bond(x, y) == state.bond(y, x)


def test_a_forsaken_faith_stops_binding() -> None:
    state = bond_world()
    state.apply(forsake("b", time=2.0))
    assert state.bond("a", "b") == 0.0


# ---- generators and folds ---------------------------------------------------------------------


def test_faith_and_schism_names_are_unique_deterministic_and_capped() -> None:
    def names() -> list[str]:
        rng, taken = random.Random(9), set[str]()
        made = [lore.faith_name(rng, taken) for _ in range(60)]
        return [*made, lore.schism_name(rng, made[0], taken), lore.schism_name(rng, made[0], taken)]

    first = names()
    assert first == names()
    assert len(set(first)) == len(first)
    assert all(0 < len(n) <= lore.MAX_NAME for n in first)
    chain_rng, chain_taken = random.Random(1), set[str]()
    chain = lore.faith_name(chain_rng, chain_taken)
    for _ in range(40):  # a long line of reforms never outgrows the limit
        chain = lore.schism_name(chain_rng, chain, chain_taken)
        assert 0 < len(chain) <= lore.MAX_NAME


def test_a_schism_name_contains_its_parents_and_tenets_are_inherited() -> None:
    name = lore.schism_name(random.Random(1), "the Path of the Silver Tide", set())
    assert name.endswith("Path of the Silver Tide")
    rng = random.Random(2)
    fresh = lore.tenets_for(rng)
    assert len(set(fresh)) == 3
    drifted = lore.tenets_for(rng, fresh)
    assert len(set(drifted)) == 3
    assert len(set(drifted) & set(fresh)) >= 2


def test_a_holy_war_is_a_faith_against_its_heresy_or_a_belligerent_people_against_any_creed() -> (
    None
):
    def cause(belligerence: float, bond: float, kinship: float = 0.0) -> str:
        who = make_people("a", belligerence=belligerence, ambition=0.3)
        return lore.war_cause(who, "b", [], by_sea=False, kinship=kinship, bond=bond)

    assert cause(0.1, -1.0) == "holy_war"  # even a peaceable people fights a heresy
    assert cause(0.9, -0.5) == "holy_war"
    assert cause(0.1, -0.5) == "border"  # but not another creed, unless it is belligerent
    assert cause(0.9, 1.0) == "glory"  # a shared faith is no cause for holy war
    assert cause(0.1, 0.0, kinship=1.0) == "kindred"
    assert cause(0.1, -1.0, kinship=1.0) == "holy_war"  # kin split by faith: the faith wins out


def test_faith_history_follows_a_people_through_changes_and_forsaking() -> None:
    events = [
        found("a", "f1", name="the Old Way", tenets=["x"], time=0.0),
        adopt("b", "f1", "trade", time=5.0),
        schism("b", "f2", "f1", "reform", time=30.0),
        forsake("b", time=60.0),
        adopt("b", "f2", "conquest", time=80.0),
    ]
    first, second, third = lore.faith_history(events, "b")
    assert (first["name"], first["action"], first["via"], first["start"], first["end"]) == (
        "the Old Way",
        "adopt",
        "trade",
        5.0,
        30.0,
    )
    assert first["tenets"] == ["x"]
    assert (second["name"], second["parent"], second["end"]) == ("F2", "f1", 60.0)  # forsaken
    assert (third["action"], third["via"], third["end"]) == ("adopt", "conquest", None)
    assert lore.faith_history(events, "b", death=99.0)[-1]["end"] == 99.0
    assert lore.faith_history(events, "zzz") == []


def test_faith_history_skips_malformed_events() -> None:
    junk = [
        make_event_with(
            K.FAITH, ("a",), 1.0, {"action": "found", "via": "founding", "faith": "no"}
        ),
        make_event_with(
            K.FAITH, ("a",), 2.0, {"action": "adopt", "via": "trade", "faith": {"id": 5}}
        ),
        make_event_with(
            K.FAITH, ("a",), 3.0, {"action": "adopt", "via": "trade", "faith": {"id": "x"}}
        ),
        make_event_with(
            K.FAITH, ("a",), 3.5, {"action": "dance", "via": "trade", "faith": {"id": "x"}}
        ),
        found("a", "ok", name="Fine", time=4.0),
    ]
    (kept,) = lore.faith_history(junk, "a")
    assert kept["name"] == "Fine"


# ---- the engine -------------------------------------------------------------------------------


def busy_run(
    seed: int = 7,
    params: SimParams | None = None,
    end: float = 1500.0,
    *,
    lore_seed: str | None = None,
    fate_seed: str | None = None,
) -> SimResult:
    peoples = tuple(
        make_people(f"p{i}", belligerence=0.4 + 0.1 * i, martial=0.4 + 0.1 * i) for i in range(5)
    )
    ctx = make_ctx(
        width=40, height=30, target=40, peoples=peoples, disasters=True, splits=True, params=params
    )
    homes = assign_homes(peoples, ctx, random.Random(seed))
    # (a lore stream per seed, as a real run has: the default one is the same for every run)
    return simulate(
        ctx,
        homes,
        rng=random.Random(seed),
        start=0.0,
        end=end,
        lore_rng=random.Random(lore_seed or f"{seed}:lore"),
        fate_rng=random.Random(fate_seed or f"{seed}:fate"),
    )


def faith_events(events: tuple[Event, ...]) -> list[Event]:
    return [e for e in events if e.kind == K.FAITH]


def test_faiths_are_founded_with_unique_ids_and_names_and_every_follower_is_alive() -> None:
    result = busy_run()
    faiths = faith_events(result.events)
    defining = [body(e) for e in faiths if e.payload["action"] in ("found", "schism")]
    assert len(defining) > 5
    ids = [str(f["id"]) for f in defining]
    names = [str(f["name"]) for f in defining]
    assert len(set(ids)) == len(ids)
    assert len(set(names)) == len(names)
    for pid in result.state.faith_of:
        assert result.state.peoples[pid].alive
    for e in faiths:
        if e.payload["action"] == "schism":
            assert body(e)["parent"] in ids
            assert e.payload["via"] in ("heresy", "reform")
        if e.payload["action"] == "found":
            assert e.payload["via"] == "founding"
    assert {str(e.payload["action"]) for e in faiths} >= {"found", "adopt", "schism"}


def test_a_starting_people_may_have_no_faith_and_most_have_one() -> None:
    founded_with = 0
    total = 0
    for seed in range(1, 25):
        events = busy_run(seed=seed, end=1.0).events
        total += 5
        founded_with += sum(1 for e in faith_events(events) if e.time == 0.0)
    assert 0.65 < founded_with / total < 0.95  # about 0.8 of peoples follow a faith of their own


def test_faiths_spread_by_trade_alliance_and_conquest_and_the_conquered_take_the_victors() -> None:
    vias: dict[str, int] = {}
    for seed in range(1, 12):
        events = busy_run(seed=seed).events
        holder: dict[str, str] = {}
        last_end: dict[str, Event] = {}
        for e in events:
            if e.kind == K.WAR_ENDED:
                last_end[e.actors[0]], last_end[e.actors[1]] = e, e
            if e.kind != K.FAITH:
                continue
            pid = e.actors[0]
            if e.payload["action"] == "adopt":
                vias[str(e.payload["via"])] = vias.get(str(e.payload["via"]), 0) + 1
                if e.payload["via"] == "conquest":
                    war = last_end[pid]
                    assert war.time == e.time
                    assert war.payload["loser"] == pid  # only the conquered convert
                    assert body(e)["id"] == holder[str(war.payload["winner"])]
            if e.payload["action"] in ("found", "schism") or e.payload["action"] == "adopt":
                holder[pid] = str(body(e)["id"])
    assert vias.get("birth", 0) > 0
    assert vias.get("trade", 0) + vias.get("alliance", 0) > 0
    assert vias.get("conquest", 0) > 0


def test_a_child_follows_its_parents_faith_or_a_heresy_of_exactly_that_one() -> None:
    checked = 0
    for seed in range(1, 7):
        events = busy_run(seed=seed).events
        parent_of = {
            c: e.actors[0] for e in events if e.kind in (K.SPLIT, K.COLLAPSE) for c in e.actors[1:]
        }
        current: dict[str, str] = {}
        for e in events:
            if e.kind != K.FAITH:
                continue
            pid, found_faith = e.actors[0], body(e)
            if pid in parent_of and e.payload["via"] == "birth":
                assert found_faith["id"] == current[parent_of[pid]]
                checked += 1
            if pid in parent_of and e.payload["via"] == "heresy":
                assert found_faith["parent"] == current[parent_of[pid]]
                checked += 1
            current[pid] = str(found_faith["id"])
    assert checked > 5


def test_rebels_follow_heresies_more_often_than_secessionists() -> None:
    heresy = {"civil_war": 0, "secession": 0}
    total = {"civil_war": 0, "secession": 0}
    for seed in range(1, 40):
        events = busy_run(seed=seed).events
        by_child = {e.actors[1]: str(e.payload["cause"]) for e in events if e.kind == K.SPLIT}
        for e in faith_events(events):
            if by_child.get(e.actors[0]) in total and e.payload["via"] in ("birth", "heresy"):
                total[by_child[e.actors[0]]] += 1
                heresy[by_child[e.actors[0]]] += e.payload["via"] == "heresy"
    assert total["civil_war"] > 15
    assert total["secession"] > 15
    assert heresy["civil_war"] / total["civil_war"] > 3 * heresy["secession"] / total["secession"]


def test_reforming_rulers_found_new_faiths_and_usurpers_do_so_more_often() -> None:
    reforms = {"usurpation": 0, "heir": 0}
    reigns = {"usurpation": 0, "heir": 0}
    for seed in range(1, 25):
        events = busy_run(seed=seed).events
        reasons = {
            (e.actors[0], e.time): str(e.payload["reason"])
            for e in events
            if e.kind == K.SUCCESSION
        }
        for reason in reasons.values():
            if reason in reigns:
                reigns[reason] += 1
        for e in faith_events(events):
            if e.payload["via"] == "reform":
                reforms[reasons[(e.actors[0], e.time)]] += 1  # (it follows its succession)
    assert reforms["usurpation"] + reforms["heir"] > 5
    assert reforms["usurpation"] / reigns["usurpation"] > reforms["heir"] / reigns["heir"]


def test_a_resumed_run_gives_a_pre_faith_history_the_chance_of_faiths_once() -> None:
    ctx = make_ctx(width=30, height=10, target=40, peoples=tuple(make_people(p) for p in "abcdef"))
    state = WorldState(ctx, 0.0)
    for i, pid in enumerate("abcdef"):
        state.apply(make_event(K.FOUNDING, (pid,), region=i, population=500))
    engine = _Engine(ctx, random.Random(1), 0.0, 100.0)
    result = engine.resume(state, from_time=0.0, reserved_ids=set(), forced=[], past=[])
    assert 0 < len(result.state.faith_of) <= 6
    # a history that already holds a faith is left alone: nobody is given one retroactively
    state2 = WorldState(ctx, 0.0)
    for i, pid in enumerate("abcdef"):
        state2.apply(make_event(K.FOUNDING, (pid,), region=i, population=500))
    state2.apply(found("a", "f1", time=0.0))
    again = _Engine(ctx, random.Random(1), 0.0, 100.0).resume(
        state2, from_time=0.0, reserved_ids=set(), forced=[], past=[found("a", "f1", time=0.0)]
    )
    assert [e for e in faith_events(again.events) if e.time == 0.0] == []


def test_a_resumed_run_remembers_pinned_and_past_faith_ids_and_names() -> None:
    ctx = make_ctx(width=30, height=10, target=40, peoples=(make_people("a"), make_people("b")))
    engine = _Engine(ctx, random.Random(1), 0.0, 1.0)
    past = [found("z", "fai0007", name="the Taken Way", time=0.0)]
    pinned = replace(found("a", "fai0042", name="the Pinned Way", time=900.0), pinned=True)
    engine.resume(
        WorldState(ctx, 0.0), from_time=0.0, reserved_ids=set(), forced=[pinned], past=past
    )
    assert {"fai0007", "fai0042"} <= engine.faith_ids
    assert {"the Taken Way", "the Pinned Way"} <= engine.faith_names


# ---- the light effect -------------------------------------------------------------------------


def hub_world(effect: float, chance: float = 1.0) -> tuple[SimContext, int, list[int]]:
    peoples = tuple(
        make_people(p, sociability=1.0, mercantilism=1.0, honor=1.0, belligerence=1.0)
        for p in "abcd"
    )
    ctx = make_ctx(
        width=30,
        height=10,
        target=30,
        peoples=peoples,
        params=SimParams(
            alliance_chance=chance,
            trade_chance=chance,
            culture_affinity=0.0,
            faith_effect=effect,
        ),
    )
    hub = next(r for r in range(len(ctx.regions.regions)) if len(ctx.regions.neighbors[r]) >= 3)
    return ctx, hub, sorted(ctx.regions.neighbors[hub])[:3]


def set_up(ctx: SimContext, hub: int, around: list[int], seed: int) -> _Engine:
    engine = _Engine(ctx, random.Random(seed), 0.0, 1000.0)
    for pid, region in zip("abcd", [hub, *around], strict=True):
        engine.state.apply(make_event(K.FOUNDING, (pid,), region=region, population=500))
    engine.state.apply(found("a", "root"))
    engine.state.apply(adopt("b", "root", time=0.6))  # b shares a's faith
    engine.state.apply(schism("c", "heresy", "root", time=0.6))  # c follows a heresy of it
    engine.state.apply(found("d", "other", time=0.6))  # d follows an unrelated faith
    return engine


def test_amity_and_zeal_are_exactly_one_when_the_effect_is_off() -> None:
    engine = set_up(*hub_world(0.0), 0)
    for other in "bcd":
        assert engine._amity("a", other) == 1.0  # pyright: ignore[reportPrivateUsage]
        assert engine._zeal("a", other) == 1.0  # pyright: ignore[reportPrivateUsage]


def test_amity_and_zeal_scale_with_the_bond() -> None:
    engine = set_up(*hub_world(0.5), 0)
    amity = engine._amity  # pyright: ignore[reportPrivateUsage]
    zeal = engine._zeal  # pyright: ignore[reportPrivateUsage]
    assert amity("a", "b") == 2.0  # a shared faith
    assert amity("a", "c") == 0.5  # a heresy: unwelcome as a partner
    assert amity("a", "d") == 1.0  # other creeds: no effect on friendship
    assert zeal("a", "b") == 0.5  # a shared faith is rarely attacked
    assert zeal("a", "c") == 2.0  # a heresy most of all
    assert zeal("a", "d") == 1.5  # other creeds somewhat more
    engine.state.apply(forsake("d", time=0.7))
    assert amity("a", "d") == zeal("a", "d") == 1.0  # no faith, no effect


def pick_counts(effect: float, act: str) -> dict[str, int]:
    ctx, hub, around = hub_world(effect)
    picks = {"b": 0, "c": 0, "d": 0}
    for seed in range(600):
        engine = set_up(ctx, hub, around, seed)
        did = engine._try_alliance("a", 2.0) if act == "alliance" else engine._try_trade("a", 2.0)  # pyright: ignore[reportPrivateUsage]
        if did:
            deal = next(e for e in reversed(engine.events) if e.kind in (K.ALLIANCE, K.TRADE))
            picks[deal.actors[1]] += 1
    return picks


@pytest.mark.parametrize("act", ["alliance", "trade"])
def test_a_shared_faith_is_chosen_as_a_partner_most_often_and_a_heresy_least(act: str) -> None:
    picks = pick_counts(0.5, act)
    assert picks["b"] > picks["d"] > picks["c"]
    assert picks["b"] > 3 * picks["c"]  # weight 2 against 1/2 (and the same again in the odds)
    assert (
        0.7 < picks["d"] / (600 / 3) < 1.5
    )  # an unrelated creed is not penalised: about its share


@pytest.mark.parametrize("act", ["alliance", "trade"])
def test_with_the_effect_off_faiths_change_nothing_about_partners(act: str) -> None:
    picks = pick_counts(0.0, act)
    assert all(150 <= n <= 250 for n in picks.values()), picks


@pytest.mark.parametrize("act", ["alliance", "trade"])
def test_faiths_also_change_how_often_an_attempt_succeeds_not_just_with_whom(act: str) -> None:
    def successes(effect: float) -> int:
        ctx, hub, around = hub_world(effect, chance=0.4)
        wins = 0
        for seed in range(600):
            engine = set_up(ctx, hub, around, seed)
            wins += bool(
                engine._try_alliance("a", 2.0)  # pyright: ignore[reportPrivateUsage]
                if act == "alliance"
                else engine._try_trade("a", 2.0)  # pyright: ignore[reportPrivateUsage]
            )
        return wins

    off, on = successes(0.0), successes(0.5)
    assert 190 <= off <= 290  # about 0.4 of 600
    assert on > 1.3 * off  # kin of faith are welcomed readily (0.8), a heresy turned away (0.2)


def war_targets(effect: float) -> dict[str, int]:
    ctx, hub, around = hub_world(effect)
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


def test_rival_faiths_are_attacked_more_and_a_shared_faith_less_and_the_cause_says_so() -> None:
    hits = war_targets(0.5)
    assert hits["c"] > hits["d"] > hits["b"]
    flat = war_targets(0.0)
    assert all(150 <= n <= 250 for n in flat.values()), flat
    ctx, hub, around = hub_world(0.5)
    holy = 0
    for seed in range(200):
        engine = set_up(ctx, hub, around, seed)
        engine._maybe_declare_war("a", 2.0)  # pyright: ignore[reportPrivateUsage]
        for e in engine.events:
            if (
                e.kind == K.WAR_DECLARED
                and e.actors[0] == "a"
                and not e.payload.get("intervention")
            ):
                assert (e.payload["cause"] == "holy_war") == (e.actors[1] in ("c", "d"))
                holy += e.actors[1] in ("c", "d")
    assert holy > 0


# ---- the pin: lore alone changes nothing ------------------------------------------------------


def test_turning_the_faith_effect_on_changes_the_history_and_a_fixed_seed_repeats_it() -> None:
    # (that both effects off leaves every decision as it was before cultures and faiths is pinned by
    # test_sim_hardening.py::test_lore_never_changes_the_simulations_decisions)
    on, off = SimParams(), replace(SimParams(), faith_effect=0.0)
    assert decisions_digest(busy_run(params=on).events) != decisions_digest(
        busy_run(params=off).events
    )
    assert digest(busy_run(params=on).events) == digest(busy_run(params=on).events)


def test_flavour_never_reaches_the_odds_but_the_fate_stream_does() -> None:
    base = busy_run(lore_seed="a", fate_seed="x")
    other_flavour = busy_run(lore_seed="b", fate_seed="x")
    other_fate = busy_run(lore_seed="a", fate_seed="y")
    assert decisions_digest(base.events) == decisions_digest(other_flavour.events)
    assert digest(base.events) != digest(other_flavour.events)  # (the story did change)
    # faiths and drifts ride on the fate stream, and through the odds change the wars
    assert decisions_digest(base.events) != decisions_digest(other_fate.events)
    assert [(e.time, e.actors) for e in faith_events(base.events)] == [
        (e.time, e.actors) for e in faith_events(other_flavour.events)
    ]  # same faith events at the same moments, only their names and tenets differ


def test_faith_and_culture_ids_are_derived_from_their_names() -> None:
    import hashlib

    events = busy_run().events
    for e in events:
        if e.kind == K.FAITH and e.payload["action"] in ("found", "schism"):
            f = body(e)
            digest8 = hashlib.sha256(str(f["name"]).encode()).hexdigest()[:8]
            assert str(f["id"]).startswith(f"fai-{digest8}")
        culture = e.payload.get("culture")
        if e.kind == K.CULTURE and isinstance(culture, dict) and "name" in culture:
            c = culture
            digest8 = hashlib.sha256(str(c["name"]).encode()).hexdigest()[:8]
            assert str(c["id"]).startswith(f"cul-{digest8}")


# ---- pinned events ----------------------------------------------------------------------------


def realm_with_faith() -> tuple[SimContext, WorldState, list[int]]:
    from test_sim_split import realm

    state, owned = realm(6)
    state.apply(found("a", "fa", name="the Old Way", time=0.5))
    state.apply(found("b", "fb", name="the Other Way", time=0.5))
    return state.ctx, state, owned


def resumed(
    ctx: SimContext, state: WorldState, forced: list[Event], end: float = 40.0, seed: int = 1
) -> SimResult:
    engine = _Engine(ctx, random.Random(seed), 1.0, end, lore_rng=random.Random(seed))
    return engine.resume(
        state, from_time=1.0, reserved_ids={e.id for e in forced}, forced=forced, past=[]
    )


def test_a_pinned_collapse_that_ends_the_parent_still_passes_on_its_faith() -> None:
    from test_sim_split import collapse_event

    ctx, state, owned = realm_with_faith()
    collapse = replace(collapse_event([owned[:3], owned[3:]], [0.5, 0.5], time=5.0), pinned=True)
    result = resumed(ctx, state, [collapse])
    assert not result.state.peoples["a"].alive
    for child in ("succ0", "succ1"):
        mine = [e for e in faith_events(result.events) if e.actors == (child,) and e.time == 5.0]
        assert mine, "a child of a faithful parent follows its faith or a heresy of it"
        first = mine[0]
        assert first.payload["via"] in ("birth", "heresy")
        assert (
            body(first)["id"] == "fa"
            if first.payload["via"] == "birth"
            else body(first)["parent"] == "fa"
        )


def test_a_pinned_faith_for_a_pinned_births_child_is_not_doubled_by_an_automatic_one() -> None:
    from test_sim_split import split_event

    judged = 0
    for seed in range(1, 60):  # (the automatic path may adopt, found a heresy, or do nothing)
        ctx, state, owned = realm_with_faith()  # (a run changes the state it is given)
        birth = replace(split_event(owned[-2:], time=5.0), pinned=True)
        mine = replace(adopt("rebels", "fb", "conquest", time=5.0), pinned=True)
        result = resumed(ctx, state, [birth, mine], seed=seed)
        if "rebels" not in result.state.peoples:
            continue  # the pinned birth itself became impossible this time (and warned)
        judged += 1
        at_birth = [
            e for e in faith_events(result.events) if e.actors == ("rebels",) and e.time == 5.0
        ]
        assert [e.id for e in at_birth] == [mine.id], (
            seed
        )  # only the DM's, not also an automatic one
        assert body(at_birth[0])["id"] == "fb"
    assert judged > 25


def test_a_pinned_adoption_of_a_faith_nobody_defined_becomes_a_visible_warning() -> None:
    ctx, state, _ = realm_with_faith()
    ghost = replace(adopt("a", "ghost", "alliance", time=3.0), pinned=True, id="dm-ghost")
    result = resumed(ctx, state, [ghost])
    notes = [
        e
        for e in result.events
        if e.kind == K.NOTE and e.payload.get("warning") == "skipped_pinned_event"
    ]
    assert len(notes) == 1
    assert result.state.faith_of["a"] == "fa"  # untouched


def test_a_rival_creed_next_door_raises_the_odds_of_war_and_is_exactly_one_otherwise() -> None:
    off = set_up(*hub_world(0.0), 0)
    assert off._crusade("a") == 1.0  # pyright: ignore[reportPrivateUsage]
    on = set_up(*hub_world(0.5), 0)
    crusade = on._crusade  # pyright: ignore[reportPrivateUsage]
    assert crusade("a") == 1.5  # a heresy among the neighbours is the strongest rivalry
    on.state.apply(forsake("c", time=0.7))
    assert crusade("a") == 1.25  # only another creed (d) is left
    on.state.apply(forsake("d", time=0.8))
    assert crusade("a") == 1.0  # neighbours with no faith are no rivals
