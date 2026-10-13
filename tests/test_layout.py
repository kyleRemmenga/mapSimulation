import json
from dataclasses import replace
from pathlib import Path

import numpy as np
import pytest

from mapsimulation.history import render_events
from mapsimulation.mapgrid import Terrain
from mapsimulation.model import EventKind, ProjectConfig, SimParams, TerrainOverride
from mapsimulation.project import Project, ProjectError
from mapsimulation.regions import RegionMap, build_regions
from mapsimulation.sim.run import fill_peoples, simulate_project
from mapsimulation.storage import load_project, save_project
from sim_helpers import make_event
from test_sim_setup_run import map_png, project

K = EventKind


def simulated() -> Project:
    return simulate_project(fill_peoples(project(), 4))


# ---- the fingerprint itself ----------------------------------------


def fingerprint_of(p: Project) -> str:
    return p.region_map().fingerprint()


def test_fingerprint_is_stable_and_identifies_the_layout() -> None:
    p = project()
    assert fingerprint_of(p) == fingerprint_of(p)
    assert len(fingerprint_of(p)) == 16
    assert fingerprint_of(p) == fingerprint_of(project())  # recomputed from scratch
    other_seed = replace(p, config=replace(p.config, seed=p.config.seed + 1))
    other_size = replace(p, config=replace(p.config, target_cells_per_region=30))
    assert len({fingerprint_of(p), fingerprint_of(other_seed), fingerprint_of(other_size)}) == 3


def test_fingerprint_depends_on_shape_and_cells() -> None:
    cells = np.full((6, 8), int(Terrain.PLAINS), dtype=np.uint8)
    from mapsimulation.mapgrid import TerrainGrid

    def layout(c: np.ndarray) -> RegionMap:
        return build_regions(TerrainGrid(c), seed=0, target_cells_per_region=100)

    base = layout(cells)
    assert base.fingerprint() == layout(cells.copy()).fingerprint()
    flipped = cells.copy()
    flipped[0, 0] = int(Terrain.WATER)
    assert layout(flipped).fingerprint() != base.fingerprint()
    # same number of cells, different shape: 6x8 vs 8x6 must not collide
    assert layout(cells.reshape(8, 6)).fingerprint() != base.fingerprint()


# ---- status ----------------------------------------


def test_status_tracks_whether_ids_are_stored_and_verifiable() -> None:
    bare = fill_peoples(project(), 3)
    assert bare.layout_status() == "not-applicable"

    with_note = replace(bare, events=(make_event(K.NOTE),))
    assert with_note.layout_status() == "not-applicable"  # a note references no region
    with_region = replace(bare, events=(replace(make_event(K.NOTE), region=0),))
    assert with_region.layout_status() == "unverified"  # ids present, no fingerprint recorded

    done = simulate_project(bare)
    assert done.layout == fingerprint_of(done)
    assert done.layout_status() == "ok"


def test_status_reports_changed_when_the_layout_moves_underneath_the_history() -> None:
    done = simulated()
    sneaky = replace(
        done, config=replace(done.config, target_cells_per_region=33)
    )  # bypasses guard
    assert sneaky.layout_status() == "changed"
    with pytest.raises(ProjectError, match="layout changed"):
        sneaky.validate_references()


def test_validate_references_passes_for_an_untouched_history() -> None:
    simulated().validate_references()


def test_a_bad_layout_string_is_rejected() -> None:
    with pytest.raises(ProjectError, match="fingerprint"):
        replace(project(), layout="not-a-fingerprint")


# ---- guarded modification ----------------------------------------


def test_changes_that_do_not_touch_the_layout_keep_the_history() -> None:
    done = simulated()
    config = replace(
        done.config, sim=SimParams(war_chance=0.5), end_year=2000.0, name="Renamed world"
    )
    out = done.modified(config=config)
    assert out.events == done.events
    assert out.layout == done.layout
    assert out.layout_status() == "ok"


def test_a_layout_change_is_refused_when_history_exists() -> None:
    done = simulated()
    with pytest.raises(ProjectError, match="discard_history=True"):
        done.modified(config=replace(done.config, seed=done.config.seed + 1))
    with pytest.raises(ProjectError, match="discard_history=True"):
        done.modified(config=replace(done.config, target_cells_per_region=33))
    with pytest.raises(ProjectError, match="discard_history=True"):
        done.modified(map_bytes=map_png(seed=99))


def test_discarding_history_resets_ids_and_the_fingerprint() -> None:
    done = simulated()
    chosen = done.choose_homeland(done.peoples[0].id, 3)
    assert chosen.peoples[0].home_region == 3
    out = chosen.modified(
        config=replace(done.config, seed=done.config.seed + 1), discard_history=True
    )
    assert out.events == ()
    assert out.layout is None
    assert all(p.home_region is None for p in out.peoples)
    assert out.layout_status() == "not-applicable"
    assert out.peoples[0].name == done.peoples[0].name  # the peoples themselves survive


def _terrain_corrections(done: Project) -> tuple[ProjectConfig, ProjectConfig]:
    """(a correction that moves no region border, one that does) for the simulated project."""
    grid = done.terrain_grid()
    harmless: ProjectConfig | None = None
    harmful: ProjectConfig | None = None
    for y in range(grid.height):
        for x in range(grid.width):
            if grid.at(x, y) == Terrain.WATER:
                continue
            for terrain in (Terrain.WATER, Terrain.MOUNTAIN):
                if grid.at(x, y) == terrain:
                    continue
                config = replace(
                    done.config,
                    terrain_overrides=(TerrainOverride(x=x, y=y, terrain=terrain),),
                )
                moved = replace(done, config=config).region_map().fingerprint() != done.layout
                if moved and harmful is None:
                    harmful = config
                if not moved and harmless is None:
                    harmless = config
            if harmless is not None and harmful is not None:
                return harmless, harmful
    raise AssertionError("expected both a harmless and a harmful terrain correction to exist")


def test_a_terrain_correction_is_allowed_iff_it_keeps_the_layout() -> None:
    done = simulated()
    harmless, harmful = _terrain_corrections(done)
    kept = done.modified(config=harmless)
    assert kept.events == done.events
    assert kept.layout_status() == "ok"
    with pytest.raises(ProjectError, match="discard_history=True"):
        done.modified(config=harmful)
    assert done.modified(config=harmful, discard_history=True).events == ()


def test_modifying_a_project_without_ids_never_needs_discarding() -> None:
    bare = fill_peoples(project(), 2)
    out = bare.modified(config=replace(bare.config, seed=bare.config.seed + 5))
    assert out.config.seed == bare.config.seed + 5


def test_clear_history_keeps_peoples_and_chosen_homes() -> None:
    done = simulated()
    chosen = done.choose_homeland(done.peoples[0].id, 3)
    again = chosen.clear_history()
    assert again.events == ()
    assert again.peoples == chosen.peoples
    assert again.layout == chosen.layout  # the chosen home still needs its fingerprint
    assert simulated().clear_history().layout is None  # nothing chosen: nothing to protect


def test_choose_homeland_records_the_layout_and_validates() -> None:
    bare = fill_peoples(project(), 3)
    pid = bare.peoples[0].id
    chosen = bare.choose_homeland(pid, 2)
    assert chosen.peoples[0].home_region == 2
    assert chosen.layout == fingerprint_of(bare)
    assert chosen.layout_status() == "ok"
    with pytest.raises(ProjectError, match="does not exist"):
        bare.choose_homeland(pid, 10**6)
    with pytest.raises(ProjectError, match="unknown people"):
        bare.choose_homeland("ghost", 0)
    stale = replace(chosen, config=replace(chosen.config, seed=chosen.config.seed + 1))
    with pytest.raises(ProjectError, match="layout changed"):
        stale.choose_homeland(pid, 1)


def test_a_chosen_homeland_survives_into_the_simulation() -> None:
    bare = fill_peoples(project(), 3)
    chosen = bare.choose_homeland(bare.peoples[0].id, 4)
    out = simulate_project(chosen)
    founding = next(
        e for e in out.events if e.kind == K.FOUNDING and e.actors == (chosen.peoples[0].id,)
    )
    assert founding.region == 4
    assert out.layout_status() == "ok"


def test_simulating_on_a_stale_layout_is_refused() -> None:
    bare = fill_peoples(project(), 3)
    chosen = bare.choose_homeland(bare.peoples[0].id, 4)
    stale = replace(chosen, config=replace(chosen.config, target_cells_per_region=35))
    with pytest.raises(ProjectError, match="layout changed"):
        simulate_project(stale)


# ---- display and storage ----------------------------------------


def test_logs_show_plain_region_numbers_instead_of_wrong_names_after_a_layout_change() -> None:
    done = simulated()
    good = render_events(done)
    assert any("{" not in t and "region " not in t for t in good)
    broken = replace(done, config=replace(done.config, target_cells_per_region=33))
    assert broken.layout_status() == "changed"
    shown = render_events(broken)
    first_region_line = next(
        t for t, e in zip(shown, done.events, strict=True) if "{region:" in e.text
    )
    assert "region " in first_region_line
    assert not any("{" in t for t in shown)


def test_the_fingerprint_round_trips_through_storage(tmp_path: Path) -> None:
    done = simulated()
    save_project(done, tmp_path)
    loaded = load_project(tmp_path)
    assert loaded == done
    assert loaded.layout == done.layout
    assert loaded.layout_status() == "ok"


def test_old_files_without_a_fingerprint_load_as_unverified(tmp_path: Path) -> None:
    done = simulated()
    save_project(done, tmp_path)
    path = tmp_path / "project.json"
    doc = json.loads(path.read_text())
    del doc["layout"]
    path.write_text(json.dumps(doc))
    loaded = load_project(tmp_path)
    assert loaded.layout is None
    assert loaded.layout_status() == "unverified"


def test_a_malformed_fingerprint_in_a_file_is_rejected(tmp_path: Path) -> None:
    save_project(simulated(), tmp_path)
    path = tmp_path / "project.json"
    doc = json.loads(path.read_text())
    doc["layout"] = "../../etc/passwd"
    path.write_text(json.dumps(doc))
    with pytest.raises(ProjectError, match="layout"):
        load_project(tmp_path)
