from io import BytesIO

import numpy as np
import pytest
from hypothesis import given
from hypothesis import strategies as st
from PIL import Image

from mapsimulation.mapgrid import (
    DEFAULT_PALETTE,
    MapImageError,
    Terrain,
    TerrainGrid,
    classify_pixels,
    grid_from_image_bytes,
)


def png_bytes(img: Image.Image) -> bytes:
    buf = BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()


def solid(color: tuple[int, int, int], size: tuple[int, int] = (4, 3)) -> bytes:
    return png_bytes(Image.new("RGB", size, color))


@pytest.mark.parametrize("terrain", list(Terrain))
def test_palette_colors_classify_to_their_own_terrain(terrain: Terrain) -> None:
    grid = grid_from_image_bytes(solid(DEFAULT_PALETTE[terrain]))
    assert all(grid.at(x, y) == terrain for x in range(grid.width) for y in range(grid.height))


def test_noisy_colors_classify_to_nearest() -> None:
    r, g, b = DEFAULT_PALETTE[Terrain.WATER]
    grid = grid_from_image_bytes(solid((r + 8, g - 6, b + 5)))
    assert grid.at(0, 0) == Terrain.WATER


def test_axis_order_is_x_column_y_row() -> None:
    img = Image.new("RGB", (5, 2), DEFAULT_PALETTE[Terrain.WATER])
    img.putpixel((4, 1), DEFAULT_PALETTE[Terrain.MOUNTAIN])  # x=4 (col), y=1 (row)
    grid = grid_from_image_bytes(png_bytes(img))
    assert (grid.width, grid.height) == (5, 2)
    assert grid.at(4, 1) == Terrain.MOUNTAIN
    assert grid.at(0, 0) == Terrain.WATER


def test_downscales_to_max_dimension() -> None:
    grid = grid_from_image_bytes(
        solid(DEFAULT_PALETTE[Terrain.PLAINS], (400, 200)), max_dimension=100
    )
    assert (grid.width, grid.height) == (100, 50)


def test_small_image_not_upscaled() -> None:
    grid = grid_from_image_bytes(
        solid(DEFAULT_PALETTE[Terrain.PLAINS], (10, 10)), max_dimension=100
    )
    assert (grid.width, grid.height) == (10, 10)


def test_transparent_pixels_treated_as_white_snow() -> None:
    img = Image.new("RGBA", (2, 2), (0, 0, 0, 0))
    grid = grid_from_image_bytes(png_bytes(img))
    assert grid.at(0, 0) == Terrain.SNOW


@pytest.mark.parametrize("data", [b"", b"not an image", b"\x89PNG\r\n\x1a\ngarbage"])
def test_invalid_bytes_raise_map_image_error(data: bytes) -> None:
    with pytest.raises(MapImageError):
        grid_from_image_bytes(data)


def test_oversized_image_rejected(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("mapsimulation.mapgrid.MAX_SOURCE_PIXELS", 10)
    with pytest.raises(MapImageError, match="too large"):
        grid_from_image_bytes(solid((0, 0, 0), (4, 4)))


def test_invalid_max_dimension() -> None:
    with pytest.raises(ValueError, match="max_dimension"):
        grid_from_image_bytes(solid((0, 0, 0)), max_dimension=0)


def test_overrides_return_new_grid_and_leave_original() -> None:
    grid = grid_from_image_bytes(solid(DEFAULT_PALETTE[Terrain.WATER]))
    edited = grid.with_overrides({(1, 2): Terrain.FOREST})
    assert edited.at(1, 2) == Terrain.FOREST
    assert grid.at(1, 2) == Terrain.WATER
    assert edited != grid


def test_override_out_of_bounds_raises() -> None:
    grid = grid_from_image_bytes(solid((0, 0, 0)))
    with pytest.raises(IndexError):
        grid.with_overrides({(grid.width, 0): Terrain.FOREST})


def test_at_out_of_bounds_raises() -> None:
    grid = grid_from_image_bytes(solid((0, 0, 0)))
    with pytest.raises(IndexError):
        grid.at(-1, 0)


def test_cells_are_read_only_and_copied() -> None:
    source = np.zeros((2, 2), dtype=np.uint8)
    grid = TerrainGrid(source)
    source[0, 0] = 3
    assert grid.at(0, 0) == Terrain.WATER
    with pytest.raises(ValueError, match="read-only"):
        grid.cells[0, 0] = 1


def test_invalid_cells_rejected() -> None:
    with pytest.raises(ValueError, match="non-empty 2-D"):
        TerrainGrid(np.zeros((0, 3), dtype=np.uint8))
    with pytest.raises(ValueError, match="unknown terrain"):
        TerrainGrid(np.full((2, 2), 99, dtype=np.uint8))


@given(
    st.integers(1, 12),
    st.integers(1, 12),
    st.integers(0, 2**32 - 1),
)
def test_classification_deterministic_and_valid(w: int, h: int, seed: int) -> None:
    rng = np.random.default_rng(seed)
    rgb = rng.integers(0, 256, size=(h, w, 3), dtype=np.uint8)
    a = classify_pixels(rgb)
    b = classify_pixels(rgb)
    assert a.shape == (h, w)
    assert np.array_equal(a, b)
    assert int(a.max()) < len(Terrain)


def test_downscale_does_not_invent_terrain_at_boundaries() -> None:
    img = Image.new("RGB", (40, 4), DEFAULT_PALETTE[Terrain.WATER])
    for x in range(20, 40):
        for y in range(4):
            img.putpixel((x, y), DEFAULT_PALETTE[Terrain.SNOW])
    grid = grid_from_image_bytes(png_bytes(img), max_dimension=7)
    assert set(np.unique(grid.cells)) == {int(Terrain.WATER), int(Terrain.SNOW)}
    assert grid.at(0, 0) == Terrain.WATER
    assert grid.at(grid.width - 1, 0) == Terrain.SNOW


def test_downscale_picks_majority() -> None:
    img = Image.new("RGB", (10, 10), DEFAULT_PALETTE[Terrain.PLAINS])
    for x in range(10):
        for y in range(3):
            img.putpixel((x, y), DEFAULT_PALETTE[Terrain.FOREST])
    grid = grid_from_image_bytes(png_bytes(img), max_dimension=1)
    assert grid.at(0, 0) == Terrain.PLAINS


def test_16_bit_grayscale_rejected() -> None:
    img = Image.new("I;16", (4, 4), 30000)
    buf = BytesIO()
    img.save(buf, format="PNG")
    with pytest.raises(MapImageError, match="unsupported image mode"):
        grid_from_image_bytes(buf.getvalue())


def test_disallowed_format_rejected() -> None:
    buf = BytesIO()
    Image.new("RGB", (4, 4)).save(buf, format="TIFF")
    with pytest.raises(MapImageError):
        grid_from_image_bytes(buf.getvalue())


def test_exif_orientation_applied() -> None:
    img = Image.new("RGB", (4, 2), DEFAULT_PALETTE[Terrain.WATER])
    exif = Image.Exif()
    exif[0x0112] = 6  # rotate 90 CW on display
    buf = BytesIO()
    img.save(buf, format="JPEG", exif=exif)
    grid = grid_from_image_bytes(buf.getvalue())
    assert (grid.width, grid.height) == (2, 4)


@pytest.mark.parametrize("bad", [0, -1, 1025])
def test_max_dimension_bounds(bad: int) -> None:
    with pytest.raises(ValueError, match="max_dimension"):
        grid_from_image_bytes(solid((0, 0, 0)), max_dimension=bad)


@pytest.mark.parametrize("limit", [10, 4])  # 16px image: warning at 10, hard error at 4
def test_decompression_bomb_becomes_map_image_error(
    monkeypatch: pytest.MonkeyPatch, limit: int
) -> None:
    monkeypatch.setattr(Image, "MAX_IMAGE_PIXELS", limit)
    with pytest.raises(MapImageError):
        grid_from_image_bytes(solid((0, 0, 0), (4, 4)))


def test_override_with_invalid_terrain_value() -> None:
    grid = grid_from_image_bytes(solid((0, 0, 0)))
    with pytest.raises(ValueError, match="not a valid Terrain"):
        grid.with_overrides({(0, 0): 300})  # type: ignore[dict-item]  # deliberately invalid


def test_negative_and_float_cells_rejected() -> None:
    with pytest.raises(ValueError, match="unknown terrain"):
        TerrainGrid(np.full((2, 2), -1, dtype=np.int64))  # type: ignore[arg-type]  # deliberately wrong dtype
    with pytest.raises(ValueError, match="integer dtype"):
        TerrainGrid(np.full((2, 2), 1.5))  # type: ignore[arg-type]  # deliberately wrong dtype


def test_invalid_palettes_rejected() -> None:
    rgb = np.zeros((1, 1, 3), dtype=np.uint8)
    with pytest.raises(ValueError, match="must not be empty"):
        classify_pixels(rgb, {})
    with pytest.raises(ValueError, match=r"0\.\.255"):
        classify_pixels(rgb, {Terrain.WATER: (0, 0, 300)})


def test_classification_chunking_matches_unchunked(monkeypatch: pytest.MonkeyPatch) -> None:
    rng = np.random.default_rng(1)
    rgb = rng.integers(0, 256, size=(37, 11, 3), dtype=np.uint8)
    whole = classify_pixels(rgb)
    monkeypatch.setattr("mapsimulation.mapgrid._CLASSIFY_CHUNK_PIXELS", 25)
    assert np.array_equal(classify_pixels(rgb), whole)


@given(st.integers(0, 255), st.integers(0, 255), st.integers(0, 255))
def test_classification_matches_brute_force_nearest(r: int, g: int, b: int) -> None:
    rgb = np.array([[[r, g, b]]], dtype=np.uint8)
    got = Terrain(int(classify_pixels(rgb)[0, 0]))
    dists = {
        t: (r - c[0]) ** 2 + (g - c[1]) ** 2 + (b - c[2]) ** 2 for t, c in DEFAULT_PALETTE.items()
    }
    best = min(dists.values())
    assert dists[got] == best


def test_a_custom_palette_is_laid_over_the_default() -> None:
    from mapsimulation.mapgrid import DEFAULT_PALETTE, detection_palette

    palette = detection_palette({"water": "#010203"})
    assert palette[Terrain.WATER] == (1, 2, 3)
    assert palette[Terrain.SNOW] == DEFAULT_PALETTE[Terrain.SNOW]
    assert detection_palette({}) == DEFAULT_PALETTE


def test_suggest_palette_names_the_terrains_a_picture_uses() -> None:
    from io import BytesIO

    from PIL import Image

    from mapsimulation.mapgrid import suggest_palette

    img = Image.new("RGB", (60, 40), (0, 0, 200))  # a sea close to the default water
    for x in range(10, 50):
        for y in range(10, 30):
            img.putpixel((x, y), (20, 120, 20))  # land close to the default forest
    img.putpixel((0, 0), (255, 0, 255))  # one stray pixel is too rare to suggest
    buf = BytesIO()
    img.save(buf, format="PNG")
    suggested = suggest_palette(buf.getvalue())
    assert suggested == {"water": "#0000c8", "forest": "#147814"}


def test_suggest_palette_is_empty_when_no_colour_stands_out() -> None:
    from io import BytesIO

    from PIL import Image

    from mapsimulation.mapgrid import suggest_palette

    img = Image.new("RGB", (64, 64))
    for x in range(64):
        for y in range(64):
            img.putpixel((x, y), (x * 4, y * 4, (x * y) % 256))  # every colour is rare
    buf = BytesIO()
    img.save(buf, format="PNG")
    assert suggest_palette(buf.getvalue()) == {}


# ---- rivers: thin water lines survive the reduction ---------------------------------------------


def land_with(
    lines: list[tuple[int, int, int, int, int]], size: tuple[int, int] = (200, 200)
) -> bytes:
    """Plains with water lines drawn as (x0, y0, x1, y1, width) rectangles."""
    img = Image.new("RGB", size, DEFAULT_PALETTE[Terrain.PLAINS])
    for x0, y0, x1, y1, _ in lines:
        for x in range(x0, x1):
            for y in range(y0, y1):
                img.putpixel((x, y), DEFAULT_PALETTE[Terrain.WATER])
    return png_bytes(img)


def water(grid: TerrainGrid) -> np.ndarray:
    return grid.cells == int(Terrain.WATER)


def test_a_thin_line_is_lost_by_the_reduction_unless_rivers_are_kept() -> None:
    data = land_with([(101, 0, 102, 200, 1)])  # a 1 px vertical river (a tie would keep a 2 px one)
    assert not water(grid_from_image_bytes(data, max_dimension=50)).any()
    kept = water(grid_from_image_bytes(data, max_dimension=50, keep_rivers=True))
    columns = np.flatnonzero(kept.any(axis=0))
    assert len(columns) == 1  # one cell wide
    assert kept[:, columns[0]].all()  # from edge to edge, unbroken


def test_a_diagonal_river_stays_one_connected_line() -> None:
    img = Image.new("RGB", (200, 200), DEFAULT_PALETTE[Terrain.PLAINS])
    for i in range(200):
        for w in range(2):
            img.putpixel((i, min(199, i + w)), DEFAULT_PALETTE[Terrain.WATER])
    kept = water(grid_from_image_bytes(png_bytes(img), max_dimension=50, keep_rivers=True))
    cells = {(int(x), int(y)) for y, x in zip(*np.nonzero(kept), strict=True)}
    assert len(cells) >= 50
    start = next(iter(sorted(cells)))
    seen, stack = {start}, [start]
    while stack:  # 4-connected: a diagonal step must have been bridged
        x, y = stack.pop()
        for n in ((x + 1, y), (x - 1, y), (x, y + 1), (x, y - 1)):
            if n in cells and n not in seen:
                seen.add(n)
                stack.append(n)
    assert seen == cells


def test_lakes_and_seas_are_not_fattened_into_rivers() -> None:
    img = Image.new("RGB", (200, 200), DEFAULT_PALETTE[Terrain.PLAINS])
    for x in range(40, 120):  # a lake 80 px square
        for y in range(60, 140):
            img.putpixel((x, y), DEFAULT_PALETTE[Terrain.WATER])
    data = png_bytes(img)
    plain = grid_from_image_bytes(data, max_dimension=50)
    kept = grid_from_image_bytes(data, max_dimension=50, keep_rivers=True)
    assert kept == plain


def test_the_option_off_changes_nothing_and_never_removes_water() -> None:
    data = land_with([(101, 0, 102, 200, 1), (0, 51, 200, 52, 1)])
    off = grid_from_image_bytes(data, max_dimension=50)
    default = grid_from_image_bytes(data, max_dimension=50, keep_rivers=False)
    on = grid_from_image_bytes(data, max_dimension=50, keep_rivers=True)
    assert off == default
    assert (water(on) >= water(off)).all()  # only adds water
    assert water(on).sum() > water(off).sum()


def test_a_picture_already_small_enough_is_read_as_it_is() -> None:
    data = land_with([(10, 0, 11, 40, 1)], size=(40, 40))
    plain = grid_from_image_bytes(data, max_dimension=64)
    assert grid_from_image_bytes(data, max_dimension=64, keep_rivers=True) == plain
    assert water(plain)[:, 10].all()


@given(
    x=st.integers(5, 190),
    width=st.integers(1, 3),
    reduce_to=st.sampled_from([25, 40, 50, 100]),
)
def test_a_straight_river_always_survives_at_most_two_cells_wide(
    x: int, width: int, reduce_to: int
) -> None:
    data = land_with([(x, 0, x + width, 200, width)])
    kept = water(grid_from_image_bytes(data, max_dimension=reduce_to, keep_rivers=True))
    columns = np.flatnonzero(kept.any(axis=0))
    assert 1 <= len(columns) <= 2
    assert kept[:, columns].any(axis=1).all()  # no gap from the top to the bottom


def test_specks_ponds_and_short_marks_are_not_kept_as_rivers() -> None:
    img = Image.new("RGB", (300, 300), DEFAULT_PALETTE[Terrain.PLAINS])
    img.putpixel((150, 150), DEFAULT_PALETTE[Terrain.WATER])  # a stray dot
    for x in range(40, 50):  # a short scratch, far below a river's length
        img.putpixel((x, 90), DEFAULT_PALETTE[Terrain.WATER])
    data = png_bytes(img)
    plain = grid_from_image_bytes(data, max_dimension=100)
    assert grid_from_image_bytes(data, max_dimension=100, keep_rivers=True) == plain


def test_a_straight_coast_is_not_turned_into_a_river() -> None:
    img = Image.new("RGB", (200, 200), DEFAULT_PALETTE[Terrain.WATER])
    for x in range(80, 200):  # land on the right, sea on the left
        for y in range(200):
            img.putpixel((x, y), DEFAULT_PALETTE[Terrain.PLAINS])
    data = png_bytes(img)
    plain = grid_from_image_bytes(data, max_dimension=50)
    assert grid_from_image_bytes(data, max_dimension=50, keep_rivers=True) == plain
