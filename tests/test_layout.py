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
    assert any("{region:" in e.text for e in done.events)  # the history really names regions
    assert not any("region " in t and "{" in t for t in good)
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


# ---- regressions from review of the fingerprint logic --------------------------


def stale(p: Project, **config_changes: object) -> Project:
    """A project whose layout inputs were changed behind modified()'s back."""
    return replace(p, config=replace(p.config, **config_changes))


def test_an_unverified_project_cannot_be_blessed_by_choosing_a_homeland() -> None:
    done = simulated()
    unverified = stale(replace(done, layout=None), seed=done.config.seed + 9)
    assert unverified.layout_status() == "unverified"
    with pytest.raises(ProjectError, match="cannot be verified"):
        unverified.choose_homeland(done.peoples[0].id, 0)
    recovered = unverified.discard_history().choose_homeland(done.peoples[0].id, 0)
    assert recovered.layout_status() == "ok"
    assert recovered.events == ()


def test_a_project_that_is_already_stale_can_be_recovered() -> None:
    done = simulated()
    chosen = done.choose_homeland(done.peoples[0].id, 3)
    broken = stale(chosen, target_cells_per_region=33)
    assert broken.layout_status() == "changed"
    with pytest.raises(ProjectError, match="out of date"):
        broken.modified(config=replace(broken.config, name="rename only"))
    fixed = broken.modified(config=broken.config, discard_history=True)
    assert fixed.events == ()
    assert fixed.layout is None
    assert all(p.home_region is None for p in fixed.peoples)
    assert fixed.layout_status() == "not-applicable"
    fixed.choose_homeland(fixed.peoples[0].id, 0)  # and it is usable again


def test_restoring_the_original_settings_makes_a_stale_project_valid_again() -> None:
    done = simulated()
    broken = stale(done, target_cells_per_region=33)
    assert broken.layout_status() == "changed"
    restored = broken.modified(config=done.config)
    assert restored.events == done.events
    assert restored.layout_status() == "ok"


def test_a_stale_fingerprint_with_nothing_to_protect_is_dropped() -> None:
    done = simulated()
    orphaned_record = replace(
        done, events=(), peoples=tuple(replace(p, home_region=None) for p in done.peoples)
    )
    assert orphaned_record.layout is not None
    assert orphaned_record.layout_status() == "not-applicable"
    moved = orphaned_record.modified(config=replace(done.config, seed=done.config.seed + 1))
    assert moved.layout is None
    chosen = moved.choose_homeland(moved.peoples[0].id, 1)
    assert chosen.layout_status() == "ok"  # no false "changed" from the leftover record


def test_unverified_projects_can_still_change_non_layout_settings() -> None:
    done = simulated()
    unverified = replace(done, layout=None)
    ok = unverified.modified(config=replace(done.config, sim=SimParams(war_chance=0.5)))
    assert ok.events == done.events
    with pytest.raises(ProjectError, match="cannot be verified"):
        unverified.modified(config=replace(done.config, seed=done.config.seed + 1))


def test_region_placeholders_in_note_text_count_as_references() -> None:
    bare = fill_peoples(project(), 2)
    note = replace(make_event(K.NOTE), text="A battle at {region:3}.")
    with_note = replace(bare, events=(note,))
    assert with_note.has_region_references()
    assert with_note.layout_status() == "unverified"
    with pytest.raises(ProjectError, match="cannot be verified"):
        with_note.modified(config=replace(bare.config, seed=bare.config.seed + 77))
    prose = replace(bare, events=(replace(make_event(K.NOTE), text="No places here."),))
    assert not prose.has_region_references()


def test_every_layout_input_is_noticed() -> None:
    done = simulated()
    cases = {
        "seed": replace(done.config, seed=done.config.seed + 1),
        "target": replace(
            done.config, target_cells_per_region=done.config.target_cells_per_region + 7
        ),
        "max_dimension": replace(done.config, max_dimension=40),
    }
    for label, config in cases.items():
        with pytest.raises(ProjectError, match="discard_history=True"):
            done.modified(config=config)
        assert label  # (parametrised by hand so a failure names the input in the traceback)
    with pytest.raises(ProjectError, match="discard_history=True"):
        done.modified(map_bytes=map_png(seed=99))


def test_fingerprint_bytes_are_platform_independent() -> None:
    import hashlib

    regions = project().region_map()
    expected = hashlib.sha256(f"{regions.height}x{regions.width}:".encode())
    expected.update(regions.labels.astype("<i4").tobytes())
    assert regions.fingerprint() == expected.hexdigest()[:16]


def test_layout_preserving_edits_reuse_the_expensive_caches() -> None:
    done = simulated()
    grid, regions = done.terrain_grid(), done.region_map()
    renamed = done.rename_people(done.peoples[0].id, "Renamed")
    assert renamed.terrain_grid() is grid
    assert renamed.region_map() is regions
    tuned = done.modified(config=replace(done.config, sim=SimParams(war_chance=0.5)))
    assert tuned.region_map() is regions
    homed = done.choose_homeland(done.peoples[0].id, 2)
    assert homed.region_map() is regions
    assert (
        done.modified(
            config=replace(done.config, seed=done.config.seed + 1), discard_history=True
        ).region_map()
        is not regions
    )


def test_a_terrain_tweak_that_moves_no_border_keeps_history_replayable() -> None:
    """Documented trade-off: ids stay valid, derived populations recompute from new terrain."""
    from mapsimulation.sim.state import SimContext, replay

    done = simulated()
    harmless, _ = _terrain_corrections(done)
    kept = done.modified(config=harmless)
    assert kept.events == done.events
    ctx = SimContext(kept.region_map(), {p.id: p for p in kept.peoples}, kept.config.sim)
    state = replay(ctx, kept.ordered_events(), kept.config.start_year)  # must not raise
    original = SimContext(done.region_map(), {p.id: p for p in done.peoples}, done.config.sim)
    assert replay(original, done.ordered_events(), done.config.start_year).owner == state.owner


@pytest.mark.parametrize(
    ("payload", "label"),
    [
        ({"regions": [0, 99999]}, "regions"),
        ({"lost_regions": [99999]}, "lost_regions"),
        ({"regions_taken": [99999]}, "regions_taken"),
        ({"from_region": 99999}, "from_region"),
    ],
)
def test_region_ids_inside_event_payloads_are_range_checked(
    payload: dict[str, object], label: str
) -> None:
    base = fill_peoples(project(), 2)
    event = replace(make_event(K.NOTE), text="x", payload=payload)  # type: ignore[arg-type]
    broken = replace(base, events=(event,))
    with pytest.raises(ProjectError, match="has region 99999"):
        broken.validate_references()
    assert label


def test_the_map_scale_is_display_only() -> None:
    """Setting km_per_cell neither redraws the regions nor trips the history guard."""
    p = simulated()
    scaled = p.modified(config=replace(p.config, km_per_cell=12.5))
    assert fingerprint_of(scaled) == fingerprint_of(p)
    assert scaled.events == p.events
    assert scaled.layout_status() == p.layout_status()


def test_a_bad_map_scale_is_refused() -> None:
    for bad in (-1.0, float("inf"), float("nan"), 10_001.0):
        with pytest.raises(ValueError):  # noqa: PT011 (pydantic's ValidationError is a ValueError)
            ProjectConfig(name="x", km_per_cell=bad)
