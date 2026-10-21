import dataclasses

import pytest
from hypothesis import given
from hypothesis import strategies as st
from pydantic import JsonValue, TypeAdapter, ValidationError

from mapsimulation.mapgrid import Terrain
from mapsimulation.model import (
    TRAIT_FIELDS,
    Event,
    EventKind,
    People,
    ProjectConfig,
    TerrainOverride,
)


def test_people_defaults_and_validation() -> None:
    p = People(id="ash-clans", name="  Ash Clans ")
    assert p.name == "Ash Clans"
    assert [getattr(p, f) for f in TRAIT_FIELDS] == [0.5] * len(TRAIT_FIELDS)
    assert p.origin == "dm"
    assert p.home_region is None


@pytest.mark.parametrize(
    "kwargs",
    [
        {"id": "Bad Id", "name": "x"},
        {"id": "", "name": "x"},
        {"id": "a", "name": ""},
        {"id": "a", "name": "x", "color": "red"},
        {"id": "a", "name": "x", "belligerence": 1.5},
        {"id": "a", "name": "x", "honor": float("nan")},
        {"id": "a", "name": "x", "aggression": 0.5},
        {"id": "a", "name": "x", "home_region": -1},
        {"id": "a", "name": "x", "origin": "bot"},
        {"id": "a", "name": "x", "surprise": 1},
    ],
)
def test_people_rejects_invalid(kwargs: dict[str, object]) -> None:
    with pytest.raises(ValidationError):
        People(**kwargs)  # type: ignore[arg-type]  # deliberately invalid


@pytest.mark.parametrize(
    "kwargs",
    [
        {"time": float("inf")},
        {"time": float("nan")},
        {"kind": "explosion"},
        {"region": -2},
        {"actors": ("Not A Slug",)},
        {"source": "llm"},
        {"id": "has space"},
    ],
)
def test_event_rejects_invalid(kwargs: dict[str, object]) -> None:
    base: dict[str, object] = {"id": "e1", "time": 10.0, "kind": EventKind.NOTE}
    with pytest.raises(ValidationError):
        Event(**{**base, **kwargs})  # type: ignore[arg-type]  # deliberately invalid


def test_event_defaults_are_independent() -> None:
    a = Event(id="a", time=1.0, kind=EventKind.NOTE)
    b = Event(id="b", time=1.0, kind=EventKind.NOTE)
    a.payload["x"] = 1  # payload is documented read-only, but defaults must not be shared
    assert b.payload == {}
    assert not a.pinned
    assert a.source == "sim"


def test_config_year_order() -> None:
    with pytest.raises(ValidationError, match="end_year"):
        ProjectConfig(name="w", start_year=5, end_year=5)
    assert ProjectConfig(name="w", start_year=-100, end_year=100).seed == 0


@pytest.mark.parametrize(
    "kwargs",
    [{"seed": -1}, {"max_dimension": 0}, {"max_dimension": 5000}, {"target_cells_per_region": 0}],
)
def test_config_bounds(kwargs: dict[str, object]) -> None:
    with pytest.raises(ValidationError):
        ProjectConfig(name="w", **kwargs)  # type: ignore[arg-type]  # deliberately invalid


def test_terrain_override_by_name_round_trips_as_name() -> None:
    adapter = TypeAdapter(TerrainOverride)
    o = adapter.validate_json('{"x": 1, "y": 2, "terrain": "Forest"}')
    assert o.terrain == Terrain.FOREST
    assert adapter.dump_python(o) == {"x": 1, "y": 2, "terrain": "forest"}
    assert adapter.validate_json('{"x": 0, "y": 0, "terrain": "snow"}').terrain == Terrain.SNOW
    with pytest.raises(ValidationError, match="unknown terrain"):
        adapter.validate_json('{"x": 0, "y": 0, "terrain": "lava"}')


json_values = st.recursive(
    st.none()
    | st.booleans()
    | st.integers(-(2**31), 2**31)
    | st.floats(allow_nan=False, allow_infinity=False)
    | st.text(max_size=20),
    lambda children: (
        st.lists(children, max_size=3) | st.dictionaries(st.text(max_size=8), children, max_size=3)
    ),
    max_leaves=8,
)
clean_text = st.text(alphabet=st.characters(blacklist_categories=("Cc", "Cf", "Cs")), max_size=100)
traits = st.floats(0.0, 1.0)


@given(
    time=st.floats(-1e12, 1e12),
    text=clean_text,
    payload=st.dictionaries(st.text(max_size=8), json_values, max_size=4),
    kind=st.sampled_from(EventKind),
    pinned=st.booleans(),
)
def test_event_json_round_trip(
    time: float, text: str, payload: dict[str, JsonValue], kind: EventKind, pinned: bool
) -> None:
    event = Event(id="e1", time=time, kind=kind, text=text, payload=payload, pinned=pinned)
    adapter = TypeAdapter(Event)
    assert adapter.validate_json(adapter.dump_json(event)) == event


@given(
    name=clean_text.filter(lambda s: s.strip() != ""),
    values=st.lists(traits, min_size=len(TRAIT_FIELDS), max_size=len(TRAIT_FIELDS)),
    home=st.none() | st.integers(0, 10**6),
)
def test_people_json_round_trip(name: str, values: list[float], home: int | None) -> None:
    people = dataclasses.replace(
        People(id="p1", name=name, home_region=home),
        **dict(zip(TRAIT_FIELDS, values, strict=True)),
    )
    adapter = TypeAdapter(People)
    assert adapter.validate_json(adapter.dump_json(people)) == people


@pytest.mark.parametrize("bad", [float("nan"), float("inf"), -float("inf")])
def test_payload_rejects_non_finite_numbers_anywhere(bad: float) -> None:
    payloads: list[dict[str, JsonValue]] = [{"a": bad}, {"a": [1, {"b": bad}]}]
    for payload in payloads:
        with pytest.raises(ValidationError, match="non-finite"):
            Event(id="e", time=0.0, kind=EventKind.NOTE, payload=payload)


@pytest.mark.parametrize("name", ["bad\x00name", "evil\u202ename", "tab\tname"])
def test_names_reject_control_and_bidi_characters(name: str) -> None:
    with pytest.raises(ValidationError, match="control or formatting"):
        People(id="p", name=name)


def test_text_allows_newlines_but_not_other_control_characters() -> None:
    assert Event(id="e", time=0.0, kind=EventKind.NOTE, text="line one\nline two").text
    with pytest.raises(ValidationError):
        Event(id="e", time=0.0, kind=EventKind.NOTE, text="bell\x07")


def test_strict_mode_rejects_coercions() -> None:
    base: dict[str, object] = {"id": "e", "time": 1.0, "kind": EventKind.NOTE}
    for bad in ({"region": True}, {"time": True}, {"time": "5"}, {"pinned": 1}):
        with pytest.raises(ValidationError):
            Event(**{**base, **bad})  # type: ignore[arg-type]  # deliberately invalid
    with pytest.raises(ValidationError):
        ProjectConfig(name="w", seed="5")  # type: ignore[arg-type]  # deliberately invalid
    with pytest.raises(ValidationError):
        ProjectConfig(name="w", seed=5.0)  # type: ignore[arg-type]  # deliberately invalid


def test_actors_must_be_distinct_and_bounded() -> None:
    with pytest.raises(ValidationError, match="distinct"):
        Event(id="e", time=0.0, kind=EventKind.WAR_DECLARED, actors=("a", "a"))
    many = tuple(f"p{i}" for i in range(65))
    with pytest.raises(ValidationError):
        Event(id="e", time=0.0, kind=EventKind.NOTE, actors=many)


def test_time_and_target_upper_bounds() -> None:
    with pytest.raises(ValidationError):
        Event(id="e", time=1e300, kind=EventKind.NOTE)
    with pytest.raises(ValidationError):
        ProjectConfig(name="w", target_cells_per_region=10**9)


def test_a_born_people_is_stored_without_favour_unless_it_has_some() -> None:
    from dataclasses import replace

    from mapsimulation.model import People, people_payload

    plain = People(id="x", name="X", origin="split")
    stored = people_payload(plain)
    assert isinstance(stored, dict)
    assert "favor" not in stored  # (as it was stored before plot armor existed)
    kept = people_payload(replace(plain, favor=0.4))
    assert isinstance(kept, dict)
    assert kept["favor"] == 0.4


def test_scaled_sea_follows_the_map_size() -> None:
    from mapsimulation.model import SimParams, scaled_sea

    assert scaled_sea(SimParams(), 256).sea_range == 26.0
    assert scaled_sea(SimParams(), 1000).sea_bridge == 400.0
    tiny = scaled_sea(SimParams(), 8)
    assert (tiny.sea_range, tiny.sea_bridge) == (3.0, 10.0)
