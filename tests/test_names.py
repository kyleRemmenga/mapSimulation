import json
from dataclasses import replace
from pathlib import Path

import numpy as np
import pytest
from hypothesis import given
from hypothesis import strategies as st

from mapsimulation.history import people_log, render_events, render_text
from mapsimulation.mapgrid import Terrain, TerrainGrid
from mapsimulation.model import Event, EventKind, RegionName
from mapsimulation.names import (
    anchor_for,
    generate_names,
    orphaned,
    resolve_names,
    resolve_region,
)
from mapsimulation.project import Project, ProjectError
from mapsimulation.regions import RegionMap, build_regions
from mapsimulation.sim.engine import _taking  # pyright: ignore[reportPrivateUsage]
from mapsimulation.sim.run import fill_peoples, simulate_project
from mapsimulation.storage import load_project, save_project
from sim_helpers import make_event
from test_sim_setup_run import project


def regions_for(cells: np.ndarray, *, seed: int = 0, target: int = 20) -> RegionMap:
    return build_regions(TerrainGrid(cells), seed=seed, target_cells_per_region=target)


def terrain_map() -> np.ndarray:
    cells = np.full((30, 60), int(Terrain.WATER), dtype=np.uint8)
    cells[2:28, 2:20] = int(Terrain.MOUNTAIN)
    cells[2:28, 20:40] = int(Terrain.PLAINS)
    cells[2:28, 40:58] = int(Terrain.FOREST)
    return cells


def name_for(regions: RegionMap, region: int, text: str) -> RegionName:
    x, y = anchor_for(regions, region)
    return RegionName(x=x, y=y, name=text)


# ---- generation -------------------------------------------------------------------------


def test_generated_names_are_unique_deterministic_and_cover_every_region() -> None:
    regions = regions_for(terrain_map())
    names = generate_names(regions, seed=3)
    assert len(names) == len(regions.regions) > 10
    assert len(set(names)) == len(names)
    assert names == generate_names(regions, seed=3)
    assert names != generate_names(regions, seed=4)


def test_names_use_a_noun_that_fits_the_terrain_exactly() -> None:
    regions = regions_for(terrain_map(), target=40)
    names = generate_names(regions, seed=1)
    nouns = {
        Terrain.MOUNTAIN: {"Peaks", "Crags", "Highlands", "Heights", "Spine"},
        Terrain.PLAINS: {"Plains", "Fields", "Downs", "Vale", "Meadows", "Heath"},
        Terrain.FOREST: {"Wood", "Weald", "Forest", "Greenwood", "Grove"},
    }
    coastal = {"Coast", "Shore", "Bay", "Strand", "Reach"}
    saw_coastal = False
    for region, name in zip(regions.regions, names, strict=True):
        words = set(name.split())
        allowed: set[str] = nouns[region.dominant_terrain] | (coastal if region.coastal else set())
        assert words & allowed, f"{name!r} for {region.dominant_terrain.name}"
        saw_coastal = saw_coastal or bool(words & coastal)
        if not region.coastal:
            assert not words & coastal  # inland regions never get a coast noun
    assert saw_coastal


def test_a_regions_name_depends_only_on_its_own_location_and_terrain() -> None:
    cells = np.full((40, 70), int(Terrain.PLAINS), dtype=np.uint8)
    a = regions_for(cells, seed=1, target=30)
    b = regions_for(cells, seed=2, target=30)  # a completely different layout
    names_a = dict(zip((_key(r) for r in a.regions), generate_names(a, 7), strict=True))
    names_b = dict(zip((_key(r) for r in b.regions), generate_names(b, 7), strict=True))
    shared = names_a.keys() & names_b.keys()
    assert shared
    assert all(names_a[k] == names_b[k] for k in shared)


def _key(region: object) -> tuple[int, int, int, bool]:
    from mapsimulation.regions import Region

    assert isinstance(region, Region)
    return (
        round(region.centroid[0]),
        round(region.centroid[1]),
        int(region.dominant_terrain),
        region.coastal,
    )


def test_names_stay_unique_when_the_pool_is_exhausted() -> None:
    cells = np.full((100, 100), int(Terrain.PLAINS), dtype=np.uint8)
    regions = regions_for(cells, target=1)  # 10,000 regions, far more than distinct names
    names = generate_names(regions, seed=0)
    assert len(names) == len(set(names)) == 10_000
    assert any(name.rsplit(" ", 1)[-1] in {"II", "III", "IV", "V"} for name in names)


# ---- DM overrides -------------------------------------------------------------------------


def test_overrides_replace_generated_names_and_leave_the_rest_alone() -> None:
    regions = regions_for(terrain_map())
    generated = generate_names(regions, seed=2)
    names = resolve_names(regions, 2, [name_for(regions, 3, "The Hollow Crown")])
    assert names[3] == "The Hollow Crown"
    assert names[:3] == generated[:3]
    assert names[4:] == generated[4:]


def test_anchor_lies_inside_its_region() -> None:
    regions = regions_for(terrain_map())
    for region in regions.regions:
        x, y = anchor_for(regions, region.id)
        assert regions.region_at(x, y) == region


def test_later_overrides_win() -> None:
    regions = regions_for(terrain_map())
    names = resolve_names(
        regions, 0, [name_for(regions, 0, "First"), name_for(regions, 0, "Second")]
    )
    assert names[0] == "Second"


def test_override_follows_its_place_when_the_layout_changes() -> None:
    cells = terrain_map()
    coarse = regions_for(cells, target=60)
    fine = regions_for(cells, target=15, seed=9)
    override = name_for(coarse, 1, "Highwatch")
    target = resolve_region(fine, override)
    assert target is not None
    assert fine.region_at(override.x, override.y) == fine.regions[target]
    assert resolve_names(fine, 9, [override])[target] == "Highwatch"


def test_an_override_whose_spot_is_no_longer_land_is_orphaned_not_misplaced() -> None:
    regions = regions_for(terrain_map())
    assert regions.region_at(0, 0) is None  # water
    lost = RegionName(x=0, y=0, name="Drowned Kingdom")
    off_map = RegionName(x=10**6, y=10**6, name="Elsewhere")
    assert resolve_region(regions, lost) is None
    assert resolve_region(regions, off_map) is None
    generated = generate_names(regions, seed=5)
    assert resolve_names(regions, 5, [lost, off_map]) == generated  # applied to nothing
    live = name_for(regions, 2, "Still Here")
    assert orphaned(regions, [lost, live, off_map]) == (lost, off_map)


def test_region_name_validation() -> None:
    with pytest.raises(ValueError, match="control or formatting"):
        RegionName(x=0, y=0, name="bad\x00name")
    with pytest.raises(ValueError, match="at least 1 character"):
        RegionName(x=0, y=0, name="  ")


# ---- Project API ----------------------------------------------------------------------------


def named_project() -> Project:
    return fill_peoples(project(), 4)


def test_rename_and_reset_region() -> None:
    p = named_project()
    regions = p.region_map()
    original = p.region_names(regions)
    renamed = p.rename_region(5, "Duskmarch", regions=regions)
    assert renamed.region_names(regions)[5] == "Duskmarch"
    assert p.region_names(regions) == original  # the original project is untouched
    again = renamed.rename_region(5, "Dawnmarch", regions=regions)
    assert again.region_names(regions)[5] == "Dawnmarch"
    assert len(again.config.region_names) == 1  # renaming replaces, it does not pile up
    restored = again.reset_region_name(5, regions=regions)
    assert restored.region_names(regions) == original
    assert restored.config.region_names == ()


def test_rename_by_map_cell_is_independent_of_region_ids() -> None:
    p = named_project()
    regions = p.region_map()
    x, y = anchor_for(regions, 7)
    renamed = p.rename_region_at(x, y, "Click Target")
    assert renamed.region_names()[7] == "Click Target"
    assert renamed.config.region_names[0].x == x  # anchored exactly where the DM clicked
    assert renamed.reset_region_name_at(x, y).config.region_names == ()
    with pytest.raises(ProjectError, match="not on land"):
        p.rename_region_at(0, 0, "Sea")  # the test map has a water border
    with pytest.raises(ProjectError, match="not on land"):
        p.rename_region_at(10**6, 0, "Off")
    with pytest.raises(ProjectError, match="not on land"):
        p.reset_region_name_at(-1, 0)
    with pytest.raises(ProjectError):
        p.rename_region_at(x, y, "")


def test_renaming_errors_are_project_errors() -> None:
    p = named_project()
    with pytest.raises(ProjectError, match="does not exist"):
        p.rename_region(10**6, "Nowhere")
    with pytest.raises(ProjectError):
        p.rename_region(0, "")
    with pytest.raises(ProjectError, match="unknown people"):
        p.rename_people("ghost", "Ghosts")
    with pytest.raises(ProjectError):
        p.rename_people(p.peoples[0].id, "bad\x07name")


def test_orphans_are_kept_and_reported() -> None:
    p = named_project()
    drowned = RegionName(x=0, y=0, name="Drowned Kingdom")
    with_orphan = replace(p, config=replace(p.config, region_names=(drowned,)))
    assert with_orphan.orphaned_region_names() == (drowned,)
    renamed = with_orphan.rename_region(3, "Alive")
    assert drowned in renamed.config.region_names  # renaming never deletes unrelated DM data
    assert renamed.orphaned_region_names() == (drowned,)
    assert renamed.region_names()[3] == "Alive"


def test_too_many_names_is_a_project_error() -> None:
    p = named_project()
    cap = 20_000
    full = tuple(RegionName(x=0, y=0, name=f"Lost {i}") for i in range(cap))  # all orphans
    crowded = replace(p, config=replace(p.config, region_names=full))
    with pytest.raises(ProjectError, match="too many region names"):
        crowded.rename_region(3, "One too many")
    assert len(crowded.config.region_names) == cap  # the original is untouched


def test_derived_data_is_computed_once_per_project() -> None:
    p = named_project()
    assert p.region_map() is p.region_map()
    assert p.terrain_grid() is p.terrain_grid()
    assert p.region_names() is p.region_names()
    renamed = p.rename_region(0, "Fresh")
    assert renamed.region_map() is p.region_map()  # a rename cannot move borders: reuse the map
    assert renamed.region_names() is not p.region_names()  # but the names are recomputed
    assert renamed.region_names()[0] == "Fresh"
    assert p.region_names()[0] != "Fresh"
    reseeded = replace(p, config=replace(p.config, seed=p.config.seed + 1))
    assert reseeded.region_map() is not p.region_map()  # a different layout is a new map


def test_names_survive_save_and_load(tmp_path: Path) -> None:
    p = named_project().rename_region(2, "Ember Reach")
    save_project(p, tmp_path)
    loaded = load_project(tmp_path)
    assert loaded == p
    assert loaded.region_names()[2] == "Ember Reach"


def test_old_files_without_region_names_still_load(tmp_path: Path) -> None:
    save_project(named_project(), tmp_path)
    path = tmp_path / "project.json"
    doc = json.loads(path.read_text())
    del doc["config"]["region_names"]
    path.write_text(json.dumps(doc))
    assert load_project(tmp_path).config.region_names == ()


# ---- log text: renames propagate -------------------------------------------------------------


def test_render_text_substitutes_current_names() -> None:
    peoples = {"ash": "Ash Clans"}
    regions = ["Alpha Vale", "Beta Moor"]
    assert (
        render_text("The {people:ash} cross into {region:1}.", peoples=peoples, regions=regions)
        == "The Ash Clans cross into Beta Moor."
    )


def test_render_text_degrades_gracefully() -> None:
    out = render_text(
        "{people:gone} in {region:99} and {region:x} but {not:a-token} and { } stay",
        peoples={},
        regions=["only"],
    )
    assert out == "gone in region 99 and region x but {not:a-token} and { } stay"
    prose = "plain prose, edited by a DM"
    assert render_text(prose, peoples={}, regions=[]) == prose


def test_substitution_is_single_pass_so_names_cannot_inject_placeholders() -> None:
    out = render_text(
        "{people:a} / {region:0}",
        peoples={"a": "{region:0}"},
        regions=["{people:a}"],
    )
    assert out == "{region:0} / {people:a}"


_plain = st.text(alphabet=st.characters(blacklist_characters="{}"), max_size=20)
_token = st.one_of(
    st.sampled_from(["a", "b", "zz"]).map(
        lambda k: ("{people:" + k + "}", {"a": "Ann", "b": "Bo"}.get(k, k))
    ),
    st.integers(0, 4).map(
        lambda i: ("{region:" + str(i) + "}", ["R0", "R1", "R2"][i] if i < 3 else f"region {i}")
    ),
)


@given(st.lists(st.one_of(_plain.map(lambda t: (t, t)), _token), max_size=12))
def test_render_text_equals_the_manual_expansion(parts: list[tuple[str, str]]) -> None:
    source = "".join(p[0] for p in parts)
    expected = "".join(p[1] for p in parts)
    got = render_text(source, peoples={"a": "Ann", "b": "Bo"}, regions=["R0", "R1", "R2"])
    assert got == expected


@given(st.text(max_size=200))
def test_render_text_never_crashes_on_arbitrary_text(text: str) -> None:
    out = render_text(text, peoples={"a": "A"}, regions=["R"])
    if "{" not in text:
        assert out == text


def test_engine_log_uses_placeholders_and_renames_propagate() -> None:
    result = simulate_project(fill_peoples(project(), 5))
    war_texts = [e.text for e in result.events if e.kind == EventKind.WAR_DECLARED]
    assert war_texts  # this scenario really has wars, so the check below is not vacuous
    assert all(t.count("{people:") == 2 for t in war_texts)
    first = result.peoples[0]
    before = render_events(result)
    renamed = result.rename_people(first.id, "The Unbowed")
    after = render_events(renamed)
    assert before != after
    assert any("The Unbowed" in t for t in after)
    assert not any("The Unbowed" in t for t in before)
    assert not any("{" in t for t in after)  # nothing left unresolved

    founding_region = next(e.region for e in result.events if e.kind == EventKind.FOUNDING)
    assert founding_region is not None
    named = result.rename_region(founding_region, "Skyhold")
    assert any("Skyhold" in t for t in render_events(named))
    assert not any("Skyhold" in t for t in render_events(result))


def test_rendering_skips_the_region_map_when_no_text_needs_it(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    p = named_project()
    note = replace(make_event(EventKind.NOTE), text="No placeholders here.")
    with_note = Project(p.config, p.map_bytes, p.peoples, (note,))

    def boom(self: Project) -> None:
        raise AssertionError("region map should not be built")

    monkeypatch.setattr(Project, "region_map", boom)
    assert render_events(with_note) == ("No placeholders here.",)


def test_rendered_log_for_one_people() -> None:
    result = simulate_project(fill_peoples(project(), 4))
    pid = result.peoples[0].id
    log = people_log(result.events, pid)
    lines = render_events(result, log)
    assert len(lines) == len(log)
    assert result.peoples[0].name in lines[0]  # founding line names the people
    assert all("{" not in line for line in lines)


def test_dm_edited_text_may_be_plain_prose() -> None:
    p = named_project()
    edited = replace(make_event(EventKind.NOTE), text="A great flood, remembered in song.")
    with_note = Project(p.config, p.map_bytes, p.peoples, (edited,))
    assert render_events(with_note) == ("A great flood, remembered in song.",)


# ---- the 2,000-character log limit (regression) -------------------------------------------------


@pytest.mark.parametrize("count", [0, 1, 2, 4, 5, 6, 300, 20_000])
def test_conquest_text_stays_short_however_much_land_changes_hands(count: int) -> None:
    text = "The {people:a} defeat the {people:b}" + _taking(list(range(count))) + "."
    assert len(text) < 250
    Event(id="e", time=0.0, kind=EventKind.NOTE, text=text)  # must pass the 2,000-char validation


def test_conquest_text_wording() -> None:
    assert _taking([]) == ""
    assert _taking([7]) == ", taking {region:7}"
    assert _taking([9, 7]) == ", taking {region:7} and {region:9}"
    assert _taking([1, 2, 3, 4]) == ", taking {region:1}, {region:2}, {region:3} and {region:4}"
    assert _taking(list(range(5))).endswith("and 1 other region")
    assert _taking(list(range(10))).endswith("and 6 other regions")


def test_format_year_matches_the_ui() -> None:
    from mapsimulation.history import format_year

    assert format_year(12.9) == "Year 12"
    assert format_year(-0.5) == "1 BE"
    assert format_year(0) == "Year 0"
