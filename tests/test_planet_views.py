"""How a planet is shown: the flat projection, the globe, and the clicks and markers on them.

The browser will do exactly this arithmetic in JavaScript, so these tests pin the reference maths:
which cell is under a pixel, where a place on the sphere lands on screen, and what is hidden on
the far side.
"""

import math

import numpy as np
import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from cartulary.mapgrid import DEFAULT_PALETTE, Terrain
from cartulary.planet import make_sphere
from cartulary.planet.render import (
    cell_raster,
    flat_pixels,
    globe_pixels,
    globe_point,
    globe_position,
    terrain_colors,
)

SPHERE = make_sphere(10)
RASTER = cell_raster(SPHERE, 120, 60)


def unit(lon: float, lat: float) -> np.ndarray:
    lam, phi = math.radians(lon), math.radians(lat)
    return np.array([math.cos(phi) * math.cos(lam), math.cos(phi) * math.sin(lam), math.sin(phi)])


# ---- the cell under a pixel -------------------------------------------------------------------


def test_the_raster_is_the_nearest_cell_to_each_pixel() -> None:
    width, height = 48, 24
    raster = cell_raster(SPHERE, width, height)
    for row in (0, 5, 12, 23):
        for col in (0, 7, 24, 47):
            lon = (col + 0.5) / width * 360.0 - 180.0
            lat = 90.0 - (row + 0.5) / height * 180.0
            expected = int((SPHERE.points @ unit(lon, lat)).argmax())
            assert raster[row, col] == expected


def test_the_raster_wraps_at_the_seam_and_gathers_at_the_poles() -> None:
    chord = np.linalg.norm(SPHERE.points[RASTER[:, 0]] - SPHERE.points[RASTER[:, -1]], axis=1)
    assert chord.max() < 0.5  # the left and right edges are neighbours, not opposite sides
    assert (SPHERE.latitude[RASTER[0]] > 60).all()  # the top row is the north polar cap
    assert (SPHERE.latitude[RASTER[-1]] < -60).all()


def test_every_cell_appears_somewhere_on_a_fine_enough_raster() -> None:
    fine = cell_raster(make_sphere(4), 200, 100)
    assert set(np.unique(fine).tolist()) == set(range(make_sphere(4).count))


def test_the_flat_projection_is_the_cell_colours_laid_over_the_raster() -> None:
    cells = np.zeros(SPHERE.count, dtype=np.uint8)
    cells[::3] = Terrain.FOREST
    colors = terrain_colors(cells)
    assert tuple(colors[0]) == DEFAULT_PALETTE[Terrain.FOREST]
    assert tuple(colors[1]) == DEFAULT_PALETTE[Terrain.WATER]
    image = flat_pixels(RASTER, colors)
    assert image.shape == (60, 120, 3)
    assert image.dtype == np.uint8
    assert np.array_equal(image[10, 20], colors[RASTER[10, 20]])


# ---- the globe --------------------------------------------------------------------------------


def test_the_visible_disc_is_a_circle_and_the_rest_is_background() -> None:
    colors = np.full((SPHERE.count, 3), 200, dtype=np.uint8)
    image = globe_pixels(RASTER, colors, lon0=10.0, lat0=20.0, size=101)
    lit = (image == 200).all(axis=2)
    assert lit.sum() == pytest.approx(math.pi / 4 * 101 * 101, rel=0.03)
    assert not lit[0, 0]
    assert not lit[0, -1]
    assert lit[50, 50]
    assert tuple(image[0, 0]) == (14, 18, 28)


@settings(max_examples=25, deadline=None)
@given(lon0=st.floats(-180, 180), lat0=st.floats(-89, 89))
def test_the_middle_of_the_globe_shows_the_place_it_is_turned_toward(
    lon0: float, lat0: float
) -> None:
    ids = np.arange(SPHERE.count, dtype=np.int64)
    colors = np.stack([ids % 251, (ids // 251) % 251, ids // (251 * 251)], axis=1).astype(np.uint8)
    size = 41
    image = globe_pixels(RASTER, colors, lon0=lon0, lat0=lat0, size=size)
    shown = image[size // 2, size // 2]
    cell = int(shown[0]) + 251 * int(shown[1]) + 251 * 251 * int(shown[2])
    facing = int((SPHERE.points @ unit(lon0, lat0)).argmax())
    # (the raster is a finite sampling: the cell shown is the one facing, or one right beside it)
    assert cell == facing or cell in SPHERE.neighbors[facing]


def test_turning_a_full_circle_changes_nothing_and_a_half_turn_shows_the_far_side() -> None:
    cols = np.tile(np.arange(120, dtype=np.int32), (60, 1))
    ramp = np.arange(120, dtype=np.uint8)[:, None].repeat(3, 1)
    near = globe_pixels(cols, ramp, lon0=0.0, lat0=0.0, size=61)
    again = globe_pixels(cols, ramp, lon0=360.0, lat0=0.0, size=61)
    assert (near != again).any(axis=2).mean() < 0.02  # (rounding may flip a pixel on a boundary)
    far = globe_pixels(cols, ramp, lon0=180.0, lat0=0.0, size=61)
    assert abs(int(near[30, 30, 0]) - int(far[30, 30, 0])) in (59, 60, 61)  # half the map round


# ---- clicks and markers -----------------------------------------------------------------------


@settings(max_examples=40, deadline=None)
@given(
    lon0=st.floats(-180, 180),
    lat0=st.floats(-80, 80),
    px=st.floats(5, 95),
    py=st.floats(5, 95),
)
def test_a_click_on_the_globe_and_the_marker_it_makes_agree(
    lon0: float, lat0: float, px: float, py: float
) -> None:
    size = 100
    spot = globe_point(px, py, size, lon0, lat0)
    if spot is None:
        assert (px / size * 2 - 1) ** 2 + (py / size * 2 - 1) ** 2 > 0.999
        return
    back = globe_position(spot[0], spot[1], size, lon0, lat0)
    assert back is not None
    assert back[0] == pytest.approx(px, abs=1e-6)
    assert back[1] == pytest.approx(py, abs=1e-6)


def test_the_centre_of_the_view_is_the_place_looked_at() -> None:
    for lon0, lat0 in ((0.0, 0.0), (75.0, -30.0), (-120.0, 60.0)):
        lon, lat = globe_point(50.0, 50.0, 100, lon0, lat0) or (math.nan, math.nan)
        assert lon == pytest.approx(lon0, abs=1e-6)
        assert lat == pytest.approx(lat0, abs=1e-6)
        assert globe_position(lon0, lat0, 100, lon0, lat0) == pytest.approx((50.0, 50.0))


def test_markers_and_labels_on_the_far_side_are_hidden() -> None:
    assert globe_position(180.0, 0.0, 100, 0.0, 0.0) is None
    assert globe_position(100.0, 0.0, 100, 0.0, 0.0) is None  # just past the limb
    assert globe_position(80.0, 0.0, 100, 0.0, 0.0) is not None
    assert globe_position(0.0, -90.0, 100, 0.0, 80.0) is None  # the south pole from the north
    assert (
        globe_point(0.0, 0.0, 100, 0.0, 0.0) is None
    )  # a corner of the square is outside the disc


def test_east_is_to_the_right_and_north_is_up() -> None:
    east = globe_position(30.0, 0.0, 100, 0.0, 0.0)
    north = globe_position(0.0, 30.0, 100, 0.0, 0.0)
    assert east is not None
    assert north is not None
    assert east[0] > 50.0
    assert east[1] == pytest.approx(50.0)
    assert north[1] < 50.0
    assert north[0] == pytest.approx(50.0)
    tilted = globe_position(0.0, 80.0, 100, 0.0, 60.0)  # past the pole's side of the view
    assert tilted is not None
    assert tilted[1] < 50.0


def test_the_flat_projection_and_the_globe_name_the_same_place_for_a_click() -> None:
    cols = np.tile(np.arange(120, dtype=np.int32), (60, 1))
    rows = np.tile(np.arange(60, dtype=np.int32)[:, None], (1, 120))
    size = 81
    lon0, lat0 = 40.0, 25.0
    col_img = globe_pixels(
        cols, np.arange(120, dtype=np.uint8)[:, None].repeat(3, 1), lon0=lon0, lat0=lat0, size=size
    )
    row_img = globe_pixels(
        rows, np.arange(60, dtype=np.uint8)[:, None].repeat(3, 1), lon0=lon0, lat0=lat0, size=size
    )
    for px, py in ((40, 40), (55, 30), (25, 50), (60, 62)):
        spot = globe_point(px + 0.5, py + 0.5, size, lon0, lat0)
        assert spot is not None
        col = int((spot[0] + 180.0) / 360.0 * 120)
        row = int((90.0 - spot[1]) / 180.0 * 60)
        assert abs(int(col_img[py, px, 0]) - col) <= 1
        assert abs(int(row_img[py, px, 0]) - row) <= 1


@settings(max_examples=12, deadline=None)
@given(frequency=st.integers(3, 30), seed=st.integers(0, 10_000))
def test_the_fast_nearest_cell_search_agrees_with_brute_force(frequency: int, seed: int) -> None:
    from cartulary.planet.render import nearest_cells

    sphere = make_sphere(frequency)
    rng = np.random.default_rng(seed)
    directions = rng.normal(size=(400, 3))
    directions /= np.linalg.norm(directions, axis=1)[:, None]
    brute = (directions @ sphere.points.T).argmax(axis=1)
    assert np.array_equal(nearest_cells(sphere, directions), brute)
