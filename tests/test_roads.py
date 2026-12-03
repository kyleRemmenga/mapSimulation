"""Roads: a mask of cells over the terrain, the region borders it crosses, and what they ease."""

from dataclasses import replace
from io import BytesIO

import numpy as np
import pytest
from hypothesis import given
from hypothesis import strategies as st
from PIL import Image

from cartulary.mapgen import Template, generate_terrain
from cartulary.mapgrid import (
    DEFAULT_PALETTE,
    Terrain,
    grid_from_image_bytes,
    roads_from_image_bytes,
)
from cartulary.model import ProjectConfig, RoadEdit, SimParams
from cartulary.regions import build_regions
from cartulary.roads import apply_edits, compact_edits, road_links
from test_land_value import engine_with, strip_world


def labels_of(*rows: str) -> np.ndarray:  # pyright: ignore[reportMissingTypeArgument,reportUnknownParameterType]
    """A label grid from rows of digits ('.' is water)."""
    return np.array([[-1 if c == "." else int(c) for c in row] for row in rows], dtype=np.int32)


def mask_of(*rows: str) -> np.ndarray:  # pyright: ignore[reportMissingTypeArgument,reportUnknownParameterType]
    return np.array([[c == "#" for c in row] for row in rows], dtype=np.bool_)


# ---- road_links --------------------------------------------------------------------------


def test_touching_road_cells_of_two_regions_link_them() -> None:
    labels = labels_of("0011", "0011")
    assert road_links(labels, mask_of("..#.", "..#.")) == {}  # (a road wholly inside one region)
    assert road_links(labels, mask_of(".##.", "....")) == {(0, 1): 1.0}


def test_a_diagonal_touch_counts_both_ways() -> None:
    labels = labels_of("0011", "0011")
    assert road_links(labels, mask_of("#...", "..#.")) == {}  # (not touching)
    assert road_links(labels, mask_of(".#..", "..#.")) == {(0, 1): 1.0}
    assert road_links(labels, mask_of("..#.", ".#..")) == {(0, 1): 1.0}


def test_a_road_that_stops_at_the_border_does_not_link() -> None:
    labels = labels_of("0011", "0011")
    assert road_links(labels, mask_of("#...", "#...")) == {}
    assert road_links(labels, mask_of("#..#", "....")) == {}  # (two roads that never meet)


def test_a_bridge_over_water_joins_the_banks() -> None:
    labels = labels_of("00.11")
    assert road_links(labels, mask_of("###..")) == {}  # (the road stops short of the far bank)
    assert road_links(labels, mask_of("#####")) == {(0, 1): 1.0}
    assert road_links(labels, mask_of(".###.")) == {(0, 1): 1.0}  # (the nearest cells of each bank)


def test_a_bridge_joins_every_bank_it_touches() -> None:
    labels = labels_of("0.1", "...", "2..")
    links = road_links(labels, mask_of("###", ".#.", "#.."))
    assert set(links) == {(0, 1), (0, 2), (1, 2)}


def test_a_road_along_a_river_is_no_bridge() -> None:
    # a river a cell wide with regions on both banks, and a road laid the whole way along it
    labels = labels_of("0.1", "0.1", "0.1", "0.1", "0.1", "0.1", "2.3")
    along = mask_of(".#.", ".#.", ".#.", ".#.", ".#.", ".#.", ".#.")
    assert road_links(labels, along) == {}
    across = mask_of("###", "...", "...", "...", "...", "...", "...")
    assert road_links(labels, across) == {(0, 1): 1.0}  # (a short run across it is one)


def test_water_road_cells_alone_link_nothing() -> None:
    assert road_links(labels_of("0..1"), mask_of(".##.")) == {}


def test_road_links_rejects_mismatched_shapes() -> None:
    with pytest.raises(ValueError, match="same shape"):
        road_links(labels_of("00"), mask_of("###"))


@given(
    st.lists(st.lists(st.integers(-1, 3), min_size=5, max_size=5), min_size=4, max_size=4),
    st.lists(st.lists(st.booleans(), min_size=5, max_size=5), min_size=4, max_size=4),
)
def test_links_are_ordered_pairs_of_real_regions_and_ignore_mirroring(
    labels: list[list[int]], mask: list[list[bool]]
) -> None:
    lab = np.array(labels, dtype=np.int32)
    m = np.array(mask, dtype=np.bool_)
    links = road_links(lab, m)
    assert all(0 <= a < b for a, b in links)
    assert all(v == 1.0 for v in links.values())
    # reading the world flipped left to right finds the same regions joined
    assert road_links(lab[:, ::-1].copy(), m[:, ::-1].copy()) == links
    # more road over land never removes a link (water is different: a long run is no bridge)
    land = lab >= 0
    some = m & land & (np.arange(5) < 3)
    assert set(road_links(lab, some)) <= set(road_links(lab, land))


def test_no_road_cells_no_links_and_a_road_everywhere_links_touching_regions() -> None:
    labels = labels_of("0011", "0.22", "3322")
    assert road_links(labels, np.zeros(labels.shape, dtype=np.bool_)) == {}
    everywhere = road_links(labels, labels >= 0)
    # 0|1 and 0|2 touch (the latter on a diagonal), 1|2 and 2|3 too; 0|3 are separated by water/2
    assert set(everywhere) == {(0, 1), (0, 2), (1, 2), (2, 3), (0, 3)}


def test_a_road_colour_that_fills_the_picture_is_refused() -> None:
    img = Image.new("RGB", (30, 30), ROAD)
    buf = BytesIO()
    img.save(buf, format="PNG")
    with pytest.raises(ValueError, match="too much"):
        roads_from_image_bytes(buf.getvalue(), ROAD, max_dimension=30)


def test_compacting_drops_edits_that_change_nothing_and_keeps_the_last_per_cell() -> None:
    picture = mask_of("#..", "...")
    edits = [(0, 0, False), (0, 0, True), (1, 0, False), (2, 1, True), (2, 1, False), (9, 9, True)]
    assert (
        compact_edits(picture, edits) == []
    )  # (the eraser on bare ground, a road laid then lifted)
    assert compact_edits(picture, [(0, 0, False), (1, 1, True)]) == [(0, 0, False), (1, 1, True)]
    kept = compact_edits(picture, [(2, 1, True), (0, 0, False), (2, 1, True)])
    assert (
        apply_edits(picture, kept).tolist()
        == apply_edits(picture, [(2, 1, True), (0, 0, False), (2, 1, True)]).tolist()
    )


def test_apply_edits_can_skip_cells_off_the_map() -> None:
    mask = mask_of("..", "..")
    assert (
        apply_edits(mask, [(5, 5, True), (1, 1, True)], strict=False).tolist()
        == mask_of("..", ".#").tolist()
    )


def test_apply_edits_lays_and_clears_in_order_and_checks_bounds() -> None:
    mask = mask_of("#..", "...")
    edited = apply_edits(mask, [(1, 1, True), (0, 0, False), (2, 0, True), (2, 0, False)])
    assert edited.tolist() == mask_of("...", ".#.").tolist()
    assert mask[0, 0]  # (the original is untouched)
    with pytest.raises(IndexError):
        apply_edits(mask, [(3, 0, True)])


# ---- reading a picture -------------------------------------------------------------------

ROAD = (200, 40, 40)


def picture(size: int = 40) -> bytes:
    """Plains with a one-pixel-wide road colour line across the middle."""
    img = Image.new("RGB", (size, size), DEFAULT_PALETTE[Terrain.PLAINS])
    for x in range(size):
        img.putpixel((x, size // 2), ROAD)
    buf = BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()


def test_a_thin_road_survives_shrinking_the_picture() -> None:
    data = picture(80)
    mask = roads_from_image_bytes(data, ROAD, max_dimension=20)
    grid = grid_from_image_bytes(data, max_dimension=20)
    assert mask.shape == (grid.height, grid.width) == (20, 20)
    assert mask[10].all()
    assert mask.sum() == 20  # one row of the 20


def test_a_picture_without_the_road_colour_has_no_roads() -> None:
    assert not roads_from_image_bytes(picture(), (10, 200, 10), max_dimension=40).any()


def test_a_speck_in_the_road_colour_is_not_a_road() -> None:
    img = Image.new("RGB", (40, 40), DEFAULT_PALETTE[Terrain.PLAINS])
    img.putpixel((5, 5), ROAD)
    buf = BytesIO()
    img.save(buf, format="PNG")
    assert not roads_from_image_bytes(buf.getvalue(), ROAD, max_dimension=40).any()


def test_a_slightly_off_colour_still_counts() -> None:
    img = Image.new("RGB", (30, 30), DEFAULT_PALETTE[Terrain.PLAINS])
    for x in range(30):
        img.putpixel((x, 3), (ROAD[0] + 12, ROAD[1] - 10, ROAD[2] + 8))
    buf = BytesIO()
    img.save(buf, format="PNG")
    assert roads_from_image_bytes(buf.getvalue(), ROAD, max_dimension=30)[3].all()


def test_reading_roads_checks_its_arguments() -> None:
    with pytest.raises(ValueError, match="max_dimension"):
        roads_from_image_bytes(picture(), ROAD, max_dimension=0)
    with pytest.raises(ValueError, match="road color"):
        roads_from_image_bytes(picture(), (300, 0, 0))


# ---- the rule ----------------------------------------------------------------------------


def with_road(ctx_regions: object, pair: tuple[int, int]) -> object:
    return replace(ctx_regions, roads={(min(pair), max(pair)): 1.0})  # type: ignore[type-var]  # pyright: ignore[reportUnknownVariableType,reportArgumentType]


def test_a_road_eases_the_barrier_it_crosses() -> None:
    ctx, region = strip_world(0.0, 0.5)
    plains, mountain, forest = region["PLAINS"], region["MOUNTAIN"], region["FOREST"]
    wall = ctx.regions.barrier(plains, mountain)
    assert wall > 0.5
    roaded = replace(ctx, regions=with_road(ctx.regions, (plains, mountain)))
    engine = engine_with(roaded)
    assert roaded.regions.road(mountain, plains) == 1.0  # (either order)
    expected = 1 / (1 + 0.5 * wall * (1 - 0.5))  # road_effect 0.5 halves it
    assert engine._ease(plains, mountain) == pytest.approx(expected)  # pyright: ignore[reportPrivateUsage]
    assert engine._ease(plains, mountain) > engine_with(ctx)._ease(plains, mountain)  # pyright: ignore[reportPrivateUsage]
    # a border with no road is as before
    assert engine._ease(plains, forest) == engine_with(ctx)._ease(plains, forest)  # pyright: ignore[reportPrivateUsage]


def test_a_full_road_effect_opens_the_border_and_zero_changes_nothing() -> None:
    ctx, region = strip_world(0.0, 0.5)
    plains, mountain = region["PLAINS"], region["MOUNTAIN"]
    regions = with_road(ctx.regions, (plains, mountain))
    open_road = replace(ctx, regions=regions, params=replace(ctx.params, road_effect=1.0))
    assert engine_with(open_road)._ease(plains, mountain) == 1.0  # pyright: ignore[reportPrivateUsage]
    no_effect = replace(ctx, regions=regions, params=replace(ctx.params, road_effect=0.0))
    assert engine_with(no_effect)._ease(plains, mountain) == engine_with(ctx)._ease(  # pyright: ignore[reportPrivateUsage]
        plains, mountain
    )


def test_roads_do_nothing_when_barriers_are_off() -> None:
    ctx, region = strip_world(0.0, 0.0)
    plains, mountain = region["PLAINS"], region["MOUNTAIN"]
    roaded = replace(ctx, regions=with_road(ctx.regions, (plains, mountain)))
    assert engine_with(roaded)._ease(plains, mountain) == 1.0  # pyright: ignore[reportPrivateUsage]


def test_a_road_never_touches_isolation() -> None:
    ctx, region = strip_world(0.0, 0.5)
    plains, mountain = region["PLAINS"], region["MOUNTAIN"]
    roaded = replace(ctx, regions=with_road(ctx.regions, (plains, mountain)))
    assert engine_with(roaded)._barrier(plains, mountain) == ctx.regions.barrier(plains, mountain)  # pyright: ignore[reportPrivateUsage]


def test_a_planet_has_no_roads() -> None:
    from cartulary.planet import build_planet_regions
    from cartulary.planet.sphere import make_sphere
    from cartulary.planet.terrain import generate_planet_terrain

    sphere = make_sphere(6)
    cells = generate_planet_terrain(Template.CONTINENT, sphere, 1)
    pm = build_planet_regions(sphere, cells, seed=1, target_cells_per_region=10)
    assert pm.road(0, 1) == 0.0


# ---- the project -------------------------------------------------------------------------


def test_new_roads_never_change_the_layout_or_the_terrain() -> None:
    from cartulary.project import Project

    data = picture(60)
    base = ProjectConfig(name="R", seed=2, max_dimension=60, target_cells_per_region=40)
    plain = Project(base, data)
    roaded = Project(
        replace(base, road_color="#c82828", road_edits=(RoadEdit(x=1, y=1, road=True),)), data
    )
    assert roaded.region_map().fingerprint() == plain.region_map().fingerprint()
    assert roaded.terrain_grid() == plain.terrain_grid()
    assert plain.road_mask() is None
    mask = roaded.road_mask()
    assert mask is not None
    assert mask[30].all()
    assert mask[1, 1]


def test_a_picture_road_across_regions_links_them() -> None:
    from cartulary.project import Project

    config = ProjectConfig(
        name="R", seed=2, max_dimension=60, target_cells_per_region=40, road_color="#c82828"
    )
    project = Project(config, picture(60))
    regions = project.region_map()
    assert len(regions.regions) > 1
    assert regions.roads  # (the road runs through several regions, so it joins some)
    for a, b in regions.roads:
        assert 0 <= a < b < len(regions.regions)


def test_edits_lay_and_clear_roads_over_the_picture() -> None:
    from cartulary.project import Project

    config = ProjectConfig(
        name="R", seed=2, max_dimension=60, target_cells_per_region=40, road_color="#c82828"
    )
    project = Project(config, picture(60))
    cleared = project.evolve(
        config=replace(config, road_edits=tuple(RoadEdit(x=x, y=30, road=False) for x in range(60)))
    )
    assert cleared.road_mask() is not None
    assert not cleared.road_mask().any()  # pyright: ignore[reportOptionalMemberAccess]
    assert not cleared.region_map().roads
    assert project.region_map().roads  # (the original is unchanged: evolve gave a new project)


def test_evolve_keeps_the_layout_cache_but_not_a_stale_road_overlay() -> None:
    from cartulary.project import Project

    config = ProjectConfig(
        name="R", seed=2, max_dimension=60, target_cells_per_region=40, road_color="#c82828"
    )
    project = Project(config, picture(60))
    layout = project.region_map()
    other = project.evolve(config=replace(config, road_color=None))
    assert other.region_map().labels is not None
    assert other._derived["regions"] is project._derived["regions"]  # pyright: ignore[reportPrivateUsage]
    assert layout.roads
    assert not other.region_map().roads


def test_an_edit_off_the_map_is_refused_when_made_but_skipped_when_loaded() -> None:
    from cartulary.project import Project, ProjectError

    base = ProjectConfig(name="R", seed=2, max_dimension=60, target_cells_per_region=40)
    off = replace(base, road_edits=(RoadEdit(x=99, y=0, road=True),))
    with pytest.raises(ProjectError, match="outside"):
        Project(base, picture(60)).modified(config=off)
    saved = Project(off, picture(60))  # (e.g. a map that was shrunk after the edit was made)
    assert saved.region_map().roads == {}  # still readable; the stray edit is ignored


def test_roads_make_a_real_difference_to_a_history_only_when_on() -> None:
    """On a mountainous map, adding roads changes a history with the effects on, and changes
    nothing with ``road_effect`` at 0."""
    import random

    from cartulary.sim.engine import simulate
    from cartulary.sim.setup import assign_homes
    from cartulary.sim.state import SimContext
    from sim_helpers import make_people

    regions = build_regions(
        generate_terrain(Template.MOUNTAINOUS, 60, 40, 3),
        seed=3,
        target_cells_per_region=30,
        layout=2,
    )
    hard = {k: v for k, v in regions.barriers.items() if v > 0.3}
    assert hard
    roaded = replace(regions, roads=dict.fromkeys(hard, 1.0))
    peoples = tuple(make_people(f"p{i}", belligerence=0.4 + 0.1 * i) for i in range(4))

    def run(region_map: object, effect: float) -> tuple[object, ...]:
        params = replace(SimParams(), barrier_effect=1.0, road_effect=effect)
        ctx = SimContext(region_map, {p.id: p for p in peoples}, params)  # type: ignore[arg-type]
        homes = assign_homes(peoples, ctx, random.Random(5))
        return simulate(ctx, homes, rng=random.Random(5), start=0.0, end=600.0).events

    assert run(regions, 0.0) == run(roaded, 0.0)
    assert run(regions, 1.0) == run(regions, 1.0)  # (and it is deterministic)
    assert run(roaded, 1.0) != run(regions, 1.0)
