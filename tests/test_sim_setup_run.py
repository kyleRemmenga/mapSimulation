import random
from pathlib import Path

import numpy as np
import pytest
from PIL import Image

from mapsimulation.history import homelands, people_log
from mapsimulation.mapgrid import DEFAULT_PALETTE, Terrain
from mapsimulation.model import TRAIT_FIELDS, EventKind, People, ProjectConfig, SimParams
from mapsimulation.project import Project, ProjectError
from mapsimulation.sim.run import fill_peoples, simulate_project
from mapsimulation.sim.setup import assign_homes, generate_peoples
from mapsimulation.storage import load_project, save_project
from sim_helpers import make_ctx, make_event, make_people


def map_png(width: int = 50, height: int = 36, seed: int = 3) -> bytes:
    rng = np.random.default_rng(seed)
    img = Image.new("RGB", (width, height), DEFAULT_PALETTE[Terrain.WATER])
    for x in range(3, width - 3):
        for y in range(3, height - 3):
            land = Terrain.PLAINS if rng.random() < 0.8 else Terrain.FOREST
            img.putpixel((x, y), DEFAULT_PALETTE[land])
    from io import BytesIO

    buf = BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()


def project(**kwargs: object) -> Project:
    fields: dict[str, object] = {
        "config": ProjectConfig(name="t", seed=5, target_cells_per_region=60),
        "map_bytes": map_png(),
    }
    fields.update(kwargs)
    return Project(**fields)  # type: ignore[arg-type]


# ---- assign_homes -----------------------------------------------------------------------


def test_dm_homes_are_respected_and_others_spread_out() -> None:
    peoples = (make_people("a"), make_people("b"), make_people("c"))
    ctx = make_ctx(width=40, height=30, target=40, peoples=peoples)
    fixed = (People(id="a", name="A", home_region=0), peoples[1], peoples[2])
    homes = assign_homes(fixed, ctx, random.Random(1))
    assert homes["a"] == 0
    assert len(set(homes.values())) == 3
    # the farthest-point rule puts the next people far from region 0
    cx0, cy0 = ctx.regions.regions[0].centroid
    far = max(
        (ctx.regions.regions[r].centroid[0] - cx0) ** 2
        + (ctx.regions.regions[r].centroid[1] - cy0) ** 2
        for r in range(len(ctx.regions.regions))
    )
    bx, by = ctx.regions.regions[homes["b"]].centroid
    assert (bx - cx0) ** 2 + (by - cy0) ** 2 == pytest.approx(far)


def test_assign_homes_is_deterministic() -> None:
    peoples = tuple(make_people(f"p{i}") for i in range(4))
    ctx = make_ctx(width=40, height=30, target=40, peoples=peoples)
    assert assign_homes(peoples, ctx, random.Random(9)) == assign_homes(
        peoples, ctx, random.Random(9)
    )


def test_assign_homes_rejects_shared_homeland_and_overcrowding() -> None:
    a = People(id="a", name="A", home_region=0)
    b = People(id="b", name="B", home_region=0)
    ctx = make_ctx(peoples=(a, b))
    with pytest.raises(ProjectError, match="already another people's homeland"):
        assign_homes((a, b), ctx, random.Random(0))
    tiny = make_ctx(width=2, height=2, target=100, peoples=(make_people("a"), make_people("b")))
    with pytest.raises(ProjectError, match="not enough"):
        assign_homes((make_people("a"), make_people("b")), tiny, random.Random(0))


# ---- generate_peoples -------------------------------------------------------------------


def test_generated_peoples_are_unique_valid_and_deterministic() -> None:
    existing = (
        make_people(
            "ka",
        ),
    )
    made = generate_peoples(30, existing, random.Random(4))
    assert len(made) == 30
    assert len({p.id for p in (*existing, *made)}) == 31
    assert len({p.name for p in made}) == 30
    assert all(p.origin == "generated" for p in made)
    assert all(0.0 <= getattr(p, f) <= 1.0 for p in made for f in TRAIT_FIELDS)
    assert len({p.color for p in made}) == 30
    assert made == generate_peoples(30, existing, random.Random(4))


def test_generating_more_names_than_exist_fails_cleanly() -> None:
    with pytest.raises(ProjectError, match="unique people names"):
        generate_peoples(5000, (), random.Random(0))


# ---- simulate_project -------------------------------------------------------------------


def test_simulate_project_end_to_end(tmp_path: Path) -> None:
    base = fill_peoples(project(), 6)
    assert len(base.peoples) == 6
    result = simulate_project(base)
    assert result.events
    assert result.peoples == base.peoples  # generated homelands are not written back as DM choices
    assert set(homelands(result.events)) == {p.id for p in result.peoples}
    assert {e.kind for e in result.events} >= {EventKind.FOUNDING, EventKind.EXPANSION}
    assert result.region_map()  # every reference points at a real region
    save_project(result, tmp_path)
    assert load_project(tmp_path) == result  # history survives a save/load round trip


def test_simulate_project_is_deterministic_and_seed_sensitive() -> None:
    base = fill_peoples(project(), 5)
    assert simulate_project(base).events == simulate_project(base).events
    other = Project(
        ProjectConfig(name="t", seed=6, target_cells_per_region=60), base.map_bytes, base.peoples
    )
    assert simulate_project(other).events != simulate_project(base).events


def test_simulate_project_uses_custom_params() -> None:
    config = ProjectConfig(
        name="t", seed=5, target_cells_per_region=60, sim=SimParams(war_chance=0.0)
    )
    base = fill_peoples(project(config=config), 5)
    assert not [e for e in simulate_project(base).events if e.kind == EventKind.WAR_DECLARED]


def test_simulate_project_refuses_bad_starting_points() -> None:
    with pytest.raises(ProjectError, match="at least one people"):
        simulate_project(project())
    with_history = project(
        peoples=(make_people("a"),),
        events=(make_event(EventKind.NOTE),),
    )
    with pytest.raises(ProjectError, match="already has history"):
        simulate_project(with_history)


def test_fill_peoples_keeps_existing_and_is_deterministic() -> None:
    base = project(peoples=(People(id="mine", name="Mine"),))
    filled = fill_peoples(base, 3)
    assert filled.peoples[0].id == "mine"
    assert len(filled.peoples) == 4
    assert filled == fill_peoples(base, 3)


# ---- history log ------------------------------------------------------------------------


def test_people_log_is_chronological_and_filtered() -> None:
    result = simulate_project(fill_peoples(project(), 5))
    first = result.peoples[0].id
    log = people_log(result.events, first)
    assert log
    assert all(first in e.actors for e in log)
    assert [e.time for e in log] == sorted(e.time for e in log)
    assert log[0].kind == EventKind.FOUNDING
    assert people_log(result.events, "nobody") == ()
