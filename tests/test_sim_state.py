import math

import pytest

from cartulary.model import Event, EventKind, SimParams
from cartulary.model import EventKind as K
from cartulary.sim.state import InvalidEventError, WorldState, pair_key
from sim_helpers import make_ctx, make_event, make_event_with, make_people, replay

A, B = make_people("a"), make_people("b")


def fresh(**kwargs: object) -> tuple[WorldState, int]:
    ctx = make_ctx(peoples=(A, B), **kwargs)  # type: ignore[arg-type]
    return WorldState(ctx, 0.0), len(ctx.regions.regions)


def founded(a_region: int = 0, b_region: int = 1, **kwargs: object) -> WorldState:
    state, _ = fresh(**kwargs)
    state.apply(make_event(K.FOUNDING, ("a",), region=a_region, population=100))
    state.apply(make_event(K.FOUNDING, ("b",), region=b_region, population=100))
    return state


def adjacent_pair(state: WorldState) -> tuple[int, int]:
    for r, ns in enumerate(state.ctx.regions.neighbors):
        for n in sorted(ns):
            return r, n
    raise AssertionError("map has no adjacent regions")


# ---- founding ---------------------------------------------------------------------------


def test_founding_claims_region_and_sets_population() -> None:
    state = founded()
    assert state.owner[0] == "a"
    assert state.regions_of["a"] == {0}
    assert state.peoples["a"].population == 100
    assert state.is_alive("a")
    assert state.living() == ["a", "b"]


@pytest.mark.parametrize(
    ("kwargs", "match"),
    [
        ({"actors": ("ghost",), "region": 0, "population": 5}, "unknown people"),
        ({"actors": ("a",), "region": 1, "population": 5}, "already owned"),
        ({"actors": ("a",), "region": None, "population": 5}, "valid region"),
        ({"actors": ("a",), "region": 9999, "population": 5}, "valid region"),
        ({"actors": ("a",), "region": 2, "population": 0}, "population must be between"),
        ({"actors": ("a",), "region": 2, "population": 0.5}, "population must be between"),
        ({"actors": ("a",), "region": 2, "population": 1e13}, "population must be between"),
        ({"actors": ("a",), "region": 2, "population": "lots"}, "must be a number"),
        ({"actors": ("a",), "region": 2, "population": True}, "must be a number"),
        ({"actors": (), "region": 2, "population": 5}, "exactly 1"),
    ],
)
def test_founding_validation(kwargs: dict[str, object], match: str) -> None:
    state, _ = fresh()
    state.apply(make_event(K.FOUNDING, ("b",), region=1, population=10))
    with pytest.raises(InvalidEventError, match=match):
        state.apply(make_event(K.FOUNDING, **kwargs))  # type: ignore[arg-type]


def test_cannot_found_twice() -> None:
    state = founded()
    with pytest.raises(InvalidEventError, match="already founded"):
        state.apply(make_event(K.FOUNDING, ("a",), region=2, population=5))


# ---- population -------------------------------------------------------------------------


def test_population_follows_logistic_curve() -> None:
    state = founded()
    capacity = state.capacity_of("a")
    rate = state.ctx.params.growth_rate
    n0 = state.peoples["a"].population
    for t in (0.0, 10.0, 50.0, 500.0):
        expected = capacity / (1 + (capacity / n0 - 1) * math.exp(-rate * t))
        assert state.population_at("a", t) == pytest.approx(expected)
    assert state.population_at("a", 0.0) == pytest.approx(n0)
    assert state.population_at("a", 10_000.0) == pytest.approx(capacity)
    assert state.population_at("a", -5.0) == pytest.approx(n0)  # no time travel


def test_population_above_capacity_shrinks_toward_it() -> None:
    state, _ = fresh()
    state.apply(make_event(K.FOUNDING, ("a",), region=0, population=1e9))
    capacity = state.capacity_of("a")
    assert capacity < state.population_at("a", 0.0)
    assert capacity < state.population_at("a", 50.0) < 1e9


def test_population_is_zero_for_unknown_or_dead() -> None:
    state = founded()
    assert state.population_at("ghost", 5.0) == 0.0
    state.apply(make_event(K.EXTINCTION, ("a",), time=1.0))
    assert state.population_at("a", 5.0) == 0.0


# ---- expansion --------------------------------------------------------------------------


def test_expansion_adds_region_and_commits_growth() -> None:
    state = founded()
    target = next(iter(sorted(state.ctx.regions.neighbors_of(0) - {1})))
    before = state.population_at("a", 20.0)
    state.apply(make_event(K.EXPANSION, ("a",), time=20.0, region=target))
    assert state.owner[target] == "a"
    assert state.peoples["a"].population == pytest.approx(before)
    assert state.peoples["a"].as_of == 20.0
    assert state.capacity_of("a") > state.ctx.capacity[0]


def test_expansion_validation() -> None:
    state = founded()
    with pytest.raises(InvalidEventError, match="already owned"):
        state.apply(make_event(K.EXPANSION, ("a",), time=1.0, region=1))
    with pytest.raises(InvalidEventError, match="not a living"):
        state.apply(make_event(K.EXPANSION, ("ghost",), time=1.0, region=2))


# ---- wars -------------------------------------------------------------------------------


def test_war_declaration_rules() -> None:
    state = founded()
    state.apply(make_event(K.WAR_DECLARED, ("a", "b"), time=1.0))
    assert state.at_war("a")
    assert state.at_war("b")
    assert state.wars[pair_key("a", "b")].aggressor == "a"
    with pytest.raises(InvalidEventError, match="already at war"):
        state.apply(make_event(K.WAR_DECLARED, ("b", "a"), time=2.0))
    with pytest.raises(InvalidEventError, match="not a living"):
        state.apply(make_event(K.WAR_DECLARED, ("a", "ghost"), time=2.0))
    with pytest.raises(InvalidEventError, match="exactly 2"):
        state.apply(make_event(K.WAR_DECLARED, ("a",), time=2.0))


def at_war() -> WorldState:
    state = founded()
    state.apply(make_event(K.WAR_DECLARED, ("a", "b"), time=1.0))
    return state


def end(state: WorldState, **overrides: object) -> None:
    payload: dict[str, object] = {
        "outcome": "attacker_victory",
        "winner": "a",
        "loser": "b",
        "regions_taken": [],
        "casualties": {"a": 0.1, "b": 0.3},
    }
    payload.update(overrides)
    state.apply(make_event_with(K.WAR_ENDED, ("a", "b"), 5.0, payload))


def test_war_end_applies_casualties_transfers_regions_and_sets_truce() -> None:
    state = at_war()
    before_a = state.population_at("a", 5.0)
    before_b = state.population_at("b", 5.0)
    end(state, regions_taken=[1])
    assert state.owner[1] == "a"
    assert state.regions_of["b"] == set()
    assert state.regions_of["a"] == {0, 1}
    assert state.peoples["a"].population == pytest.approx(before_a * 0.9)
    assert state.peoples["b"].population == pytest.approx(before_b * 0.7)
    assert not state.at_war("a")
    assert state.last_war_end[pair_key("a", "b")] == 5.0


def test_defender_victory_transfers_to_defender() -> None:
    state = at_war()
    state.apply(
        make_event(
            K.EXPANSION,
            ("a",),
            time=2.0,
            region=next(iter(sorted(state.ctx.regions.neighbors_of(0) - {1}))),
        )
    )
    mine = sorted(state.regions_of["a"])[0]
    end(state, outcome="defender_victory", winner="b", loser="a", regions_taken=[mine])
    assert state.owner[mine] == "b"


def test_stalemate_changes_no_ownership() -> None:
    state = at_war()
    end(state, outcome="stalemate", winner=None, loser=None, casualties={"a": 0.1, "b": 0.1})
    assert state.owner[0] == "a"
    assert state.owner[1] == "b"
    assert not state.wars


@pytest.mark.parametrize(
    ("overrides", "match"),
    [
        ({"outcome": "draw"}, "outcome must be"),
        ({"winner": "b"}, "do not match"),
        ({"loser": "a"}, "do not match"),
        ({"regions_taken": [0]}, "does not belong"),
        ({"regions_taken": [9999]}, "does not belong"),
        ({"regions_taken": [1, 1]}, "duplicate"),
        ({"regions_taken": ["x"]}, "list of integers"),
        ({"regions_taken": [True]}, "list of integers"),
        ({"regions_taken": 5}, "list of integers"),
        ({"casualties": {"a": 1.0}}, "invalid casualty"),
        ({"casualties": {"a": -0.1}}, "invalid casualty"),
        ({"casualties": {"zed": 0.1}}, "invalid casualty"),
        ({"casualties": [0.1]}, "must be an object"),
        ({"casualties": {"a": "lots"}}, "must be a number"),
        (
            {"outcome": "stalemate", "winner": None, "loser": None, "regions_taken": [1]},
            "stalemate",
        ),
    ],
)
def test_war_end_validation(overrides: dict[str, object], match: str) -> None:
    state = at_war()
    with pytest.raises(InvalidEventError, match=match):
        end(state, **overrides)
    assert state.wars  # a rejected event leaves the war in place


def test_war_end_needs_a_matching_war() -> None:
    state = founded()
    with pytest.raises(InvalidEventError, match="no war"):
        end(state)
    state.apply(make_event(K.WAR_DECLARED, ("b", "a"), time=1.0))
    with pytest.raises(InvalidEventError, match="no war with aggressor a"):
        end(state)


# ---- extinction, ordering, kinds ---------------------------------------------------------


def test_extinction_frees_regions_and_ends_wars() -> None:
    state = at_war()
    state.apply(make_event(K.EXTINCTION, ("b",), time=3.0))
    assert not state.is_alive("b")
    assert state.owner[1] is None
    assert state.regions_of["b"] == set()
    assert not state.wars
    assert state.living() == ["a"]
    with pytest.raises(InvalidEventError, match="not a living"):
        state.apply(make_event(K.EXTINCTION, ("b",), time=4.0))
    with pytest.raises(InvalidEventError, match="already founded"):
        state.apply(make_event(K.FOUNDING, ("b",), time=4.0, region=1, population=50))


def test_time_must_not_go_backwards() -> None:
    state = founded()
    state.apply(make_event(K.NOTE, time=10.0))
    with pytest.raises(InvalidEventError, match="earlier than current time"):
        state.apply(make_event(K.NOTE, time=9.0))
    state.apply(make_event(K.NOTE, time=10.0))  # equal times are fine


def test_every_event_kind_has_a_handler() -> None:
    """A kind the reducer cannot apply must say so; none may fall through as 'not supported'."""
    for kind in EventKind:
        state = founded()
        message = ""
        try:
            state.apply(make_event(kind, ("a",), time=1.0))
        except InvalidEventError as exc:
            message = str(exc)
        assert "not supported yet" not in message, kind


def test_snapshot_identifies_state_and_replay_is_exact() -> None:
    events = (
        make_event(K.FOUNDING, ("a",), region=0, population=100),
        make_event(K.FOUNDING, ("b",), region=1, population=100),
        make_event(K.WAR_DECLARED, ("a", "b"), time=2.0),
    )
    ctx = make_ctx(peoples=(A, B))
    assert replay(ctx, events).snapshot() == replay(ctx, events).snapshot()
    assert replay(ctx, events[:2]).snapshot() != replay(ctx, events).snapshot()


def test_custom_params_change_capacity() -> None:
    small = make_ctx(peoples=(A,), params=SimParams(people_per_cell=1.0))
    big = make_ctx(peoples=(A,), params=SimParams(people_per_cell=100.0))
    assert big.capacity[0] == pytest.approx(100 * small.capacity[0])


# ---- succession (lore: rulers) -------------------------------------------------------------


def crown(pid: str = "a", time: float = 1.0, **figure: object) -> object:
    fig = {"id": "f1", "name": "Doric", **figure}
    return make_event_with(K.SUCCESSION, (pid,), time, {"figure": fig, "reason": "founding"})


def test_a_succession_sets_the_current_ruler_and_a_later_one_replaces_it() -> None:
    state = founded()
    state.apply(crown(epithet="the Bold", number=2))  # type: ignore[arg-type]
    ruler = state.rulers["a"]
    assert (ruler.id, ruler.name, ruler.number, ruler.epithet, ruler.since) == (
        "f1",
        "Doric",
        2,
        "the Bold",
        1.0,
    )
    state.apply(crown(time=5.0, id="f2", name="Edda"))  # type: ignore[arg-type]
    assert state.rulers["a"].name == "Edda"
    assert state.rulers["a"].number == 1
    assert state.rulers["a"].epithet is None
    assert "b" not in state.rulers


def test_a_succession_changes_nothing_the_rules_read() -> None:
    plain, crowned = founded(), founded()
    crowned.apply(crown())  # type: ignore[arg-type]
    assert crowned.owner == plain.owner
    assert crowned.regions_of == plain.regions_of
    assert crowned.wars == plain.wars
    assert crowned.population_at("a", 50.0) == plain.population_at("a", 50.0)


@pytest.mark.parametrize(
    "bad",
    [
        {"figure": None, "reason": "heir"},
        {"figure": {"id": "f1", "name": "X"}, "reason": "coup"},
        {"figure": {"id": "f1", "name": "X"}},
        {"figure": {"id": "has space", "name": "X"}, "reason": "heir"},
        {"figure": {"id": "x" * 41, "name": "X"}, "reason": "heir"},
        {"figure": {"id": 5, "name": "X"}, "reason": "heir"},
        {"figure": {"id": "f1", "name": ""}, "reason": "heir"},
        {"figure": {"id": "f1", "name": "N" * 500}, "reason": "heir"},
        {"figure": {"id": "f1", "name": "X", "number": 0}, "reason": "heir"},
        {"figure": {"id": "f1", "name": "X", "number": True}, "reason": "heir"},
        {"figure": {"id": "f1", "name": "X", "number": 1000}, "reason": "heir"},
        {"figure": {"id": "f1", "name": "X", "epithet": 7}, "reason": "heir"},
        {"figure": {"id": "f1", "name": "X", "epithet": "e" * 500}, "reason": "heir"},
    ],
)
def test_a_malformed_succession_is_rejected_and_leaves_no_ruler(bad: dict[str, object]) -> None:
    state = founded()
    with pytest.raises(InvalidEventError):
        state.apply(make_event_with(K.SUCCESSION, ("a",), 1.0, bad))
    assert state.rulers == {}


def test_only_a_living_people_can_have_a_ruler() -> None:
    state = founded()
    with pytest.raises(InvalidEventError, match="not a living people"):
        state.apply(crown("zzz"))  # type: ignore[arg-type]
    state.apply(crown())  # type: ignore[arg-type]
    state.apply(make_event(K.EXTINCTION, ("a",), time=2.0))
    assert "a" not in state.rulers
    with pytest.raises(InvalidEventError):
        state.apply(crown(time=3.0))  # type: ignore[arg-type]


def test_a_succession_needs_exactly_one_people() -> None:
    state = founded()
    event = make_event_with(
        K.SUCCESSION, ("a", "b"), 1.0, {"figure": {"id": "f", "name": "X"}, "reason": "heir"}
    )
    with pytest.raises(InvalidEventError):
        state.apply(event)


def test_the_ruler_survives_a_copy_without_sharing_it() -> None:
    state = founded()
    state.apply(crown())  # type: ignore[arg-type]
    clone = state.copy()
    clone.apply(crown(time=2.0, id="f2", name="Edda"))  # type: ignore[arg-type]
    assert state.rulers["a"].name == "Doric"
    assert clone.rulers["a"].name == "Edda"


# ---- regional cultures ------------------------------------------------------------------


def with_base_culture() -> WorldState:
    state = founded()
    state.apply(
        make_event(
            K.CULTURE,
            ("a",),
            time=1.0,
            culture={"id": "base", "name": "Base"},
            reason="founding",
        )
    )
    return state


def regional(regions: list[int]) -> Event:
    return make_event(
        K.CULTURE,
        ("a",),
        time=2.0,
        region=regions[0] if regions else 0,
        culture={"id": "rc", "name": "Highlanders", "parent": "base"},
        reason="drift",
        regions=regions,
    )


def test_a_regional_culture_leaves_the_peoples_own_culture_alone() -> None:
    state = with_base_culture()
    state.apply(regional([0]))
    assert state.culture_of["a"] == "base"
    assert state.regional_culture_of(0) == "rc"
    assert state.regional_culture_of(1) is None


def test_a_regional_culture_never_reaches_kinship() -> None:
    state = with_base_culture()
    state.apply(make_event(K.CULTURE, ("b",), time=1.5, culture={"id": "base"}, reason="birth"))
    before = state.kinship("a", "b")
    state.apply(regional([0]))
    assert state.kinship("a", "b") == before == 1.0


def test_a_regional_culture_stands_only_while_the_people_holds_the_region() -> None:
    state = with_base_culture()
    state.apply(regional([0]))
    state.owner[0] = "b"  # (as a conquest would leave it)
    assert state.regional_culture_of(0) is None


@pytest.mark.parametrize("regions", [[1], [0, 0], [9999], []])
def test_a_regional_culture_needs_regions_the_people_holds(regions: list[int]) -> None:
    state = with_base_culture()
    with pytest.raises(InvalidEventError, match="regions the people holds"):
        state.apply(regional(regions))


def test_a_regional_culture_can_only_be_a_drift() -> None:
    state = with_base_culture()
    event = make_event(
        K.CULTURE,
        ("a",),
        time=2.0,
        region=0,
        culture={"id": "rc", "name": "X"},
        reason="founding",
        regions=[0],
    )
    with pytest.raises(InvalidEventError, match="only be a drift"):
        state.apply(event)


def test_a_regional_culture_is_in_the_snapshot_and_survives_a_copy() -> None:
    state = with_base_culture()
    before = state.snapshot()
    state.apply(regional([0]))
    assert state.snapshot() != before
    assert state.copy().regional_culture_of(0) == "rc"
    assert state.copy().snapshot() == state.snapshot()
