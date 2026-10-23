"""Map image -> terrain grid.

Coordinate convention: cells are addressed ``(x, y)`` where ``x`` is the column
(left to right) and ``y`` is the row (top to bottom); origin is the top-left.
The underlying numpy array is indexed ``[y, x]``. One cell is one pixel of the
(possibly downscaled) source image; there are no physical units.
"""

from __future__ import annotations

import warnings
from dataclasses import dataclass
from enum import IntEnum
from io import BytesIO
from typing import TYPE_CHECKING

import numpy as np
from PIL import Image, ImageOps, UnidentifiedImageError

if TYPE_CHECKING:
    from collections.abc import Mapping

    from numpy.typing import NDArray

MAX_SOURCE_PIXELS = 25_000_000
_CLASSIFY_CHUNK_PIXELS = 1_000_000
DEFAULT_MAX_DIMENSION = 256
MAX_DIMENSION_LIMIT = 1024
ALLOWED_FORMATS = ("PNG", "JPEG", "WEBP", "GIF", "BMP")


class MapImageError(ValueError):
    """The uploaded image cannot be used as a map."""


class Terrain(IntEnum):
    WATER = 0
    PLAINS = 1
    FOREST = 2
    MOUNTAIN = 3
    DESERT = 4
    SNOW = 5


# Reference colors typical of painted fantasy maps.
DEFAULT_PALETTE: dict[Terrain, tuple[int, int, int]] = {
    Terrain.WATER: (52, 110, 170),
    Terrain.PLAINS: (130, 180, 90),
    Terrain.FOREST: (40, 100, 55),
    Terrain.MOUNTAIN: (120, 110, 100),
    Terrain.DESERT: (225, 200, 130),
    Terrain.SNOW: (240, 245, 250),
}


@dataclass(frozen=True, eq=False)
class TerrainGrid:
    """Immutable grid of terrain types."""

    cells: NDArray[np.uint8]

    def __post_init__(self) -> None:
        if self.cells.ndim != 2 or self.cells.size == 0:
            msg = "cells must be a non-empty 2-D array"
            raise ValueError(msg)
        if not np.issubdtype(self.cells.dtype, np.integer):
            msg = "cells must have an integer dtype"
            raise ValueError(msg)
        if int(self.cells.min()) < 0 or int(self.cells.max()) >= len(Terrain):
            msg = "cells contain an unknown terrain value"
            raise ValueError(msg)
        frozen = self.cells.astype(np.uint8, copy=True)
        frozen.flags.writeable = False
        object.__setattr__(self, "cells", frozen)

    @property
    def width(self) -> int:
        return int(self.cells.shape[1])

    @property
    def height(self) -> int:
        return int(self.cells.shape[0])

    def in_bounds(self, x: int, y: int) -> bool:
        return 0 <= x < self.width and 0 <= y < self.height

    def at(self, x: int, y: int) -> Terrain:
        if not self.in_bounds(x, y):
            msg = f"({x}, {y}) is outside the {self.width}x{self.height} grid"
            raise IndexError(msg)
        return Terrain(int(self.cells[y, x]))

    def with_overrides(self, overrides: Mapping[tuple[int, int], Terrain]) -> TerrainGrid:
        """Return a new grid with DM corrections applied; ``self`` is unchanged."""
        new = self.cells.copy()
        for (x, y), raw in overrides.items():
            terrain = Terrain(raw)
            if not self.in_bounds(x, y):
                msg = f"override ({x}, {y}) is outside the {self.width}x{self.height} grid"
                raise IndexError(msg)
            new[y, x] = terrain
        return TerrainGrid(new)

    def __eq__(self, other: object) -> bool:
        return isinstance(other, TerrainGrid) and np.array_equal(self.cells, other.cells)


def detection_palette(custom: Mapping[str, str]) -> dict[Terrain, tuple[int, int, int]]:
    """The default palette with a project's ``"water": "#rrggbb"`` entries laid over it."""
    palette = dict(DEFAULT_PALETTE)
    for name, hex_color in custom.items():
        palette[Terrain[name.upper()]] = (
            int(hex_color[1:3], 16),
            int(hex_color[3:5], 16),
            int(hex_color[5:7], 16),
        )
    return palette


def _validate_palette(palette: Mapping[Terrain, tuple[int, int, int]]) -> None:
    if not palette:
        msg = "palette must not be empty"
        raise ValueError(msg)
    for terrain, color in palette.items():
        if len(color) != 3 or not all(0 <= c <= 255 for c in color):
            msg = f"palette color for {terrain.name} must be three values in 0..255"
            raise ValueError(msg)


def classify_pixels(
    rgb: NDArray[np.uint8],
    palette: Mapping[Terrain, tuple[int, int, int]] = DEFAULT_PALETTE,
) -> NDArray[np.uint8]:
    """Assign each RGB pixel the terrain whose palette color is nearest (Euclidean).

    Ties resolve to the lowest terrain value. Work is chunked by rows so memory
    stays bounded regardless of image size.
    """
    _validate_palette(palette)
    terrains = sorted(palette)
    colors = np.array([palette[t] for t in terrains], dtype=np.int32)
    values = np.array([int(t) for t in terrains], dtype=np.uint8)
    height, width = rgb.shape[:2]
    out = np.empty((height, width), dtype=np.uint8)
    rows_per_chunk = max(1, _CLASSIFY_CHUNK_PIXELS // max(1, width))
    for start in range(0, height, rows_per_chunk):
        chunk = rgb[start : start + rows_per_chunk]
        pixels = chunk.reshape(-1, 3).astype(np.int32)
        dist = ((pixels[:, None, :] - colors[None, :, :]) ** 2).sum(axis=2)
        out[start : start + rows_per_chunk] = values[dist.argmin(axis=1)].reshape(chunk.shape[:2])
    return out


def _block_edges(source: int, target: int) -> NDArray[np.intp]:
    """Strictly increasing start offsets splitting ``source`` pixels into ``target`` blocks."""
    return np.floor(np.linspace(0, source, target, endpoint=False)).astype(np.intp)


def _downscale_mode(labels: NDArray[np.uint8], width: int, height: int) -> NDArray[np.uint8]:
    """Shrink a label map to ``width`` x ``height`` taking the most common label per block.

    Voting on labels (rather than blending colors) never invents terrain at boundaries.
    Ties resolve to the lowest terrain value.
    """
    src_h, src_w = labels.shape
    row_edges = _block_edges(src_h, height)
    col_edges = _block_edges(src_w, width)
    counts = np.empty((len(Terrain), height, width), dtype=np.int32)
    for terrain in Terrain:
        mask = (labels == terrain).astype(np.uint8)
        rows = np.add.reduceat(mask, row_edges, axis=0, dtype=np.int32)
        counts[terrain] = np.add.reduceat(rows, col_edges, axis=1)
    return counts.argmax(axis=0).astype(np.uint8)


def grid_from_image_bytes(
    data: bytes,
    *,
    max_dimension: int = DEFAULT_MAX_DIMENSION,
    palette: Mapping[Terrain, tuple[int, int, int]] = DEFAULT_PALETTE,
) -> TerrainGrid:
    """Decode an uploaded image and classify it into a ``TerrainGrid``.

    Pixels are classified at full resolution, then reduced so the longest side is at
    most ``max_dimension`` by majority vote per block. EXIF orientation is applied.
    Only PNG/JPEG/WEBP/GIF/BMP are accepted. Only the first frame of animated or
    multi-page images is used. Transparent pixels count as white. Raises
    ``MapImageError`` for undecodable, oversized, or unsupported (16/32-bit
    grayscale, float) images.
    """
    if not 1 <= max_dimension <= MAX_DIMENSION_LIMIT:
        msg = f"max_dimension must be between 1 and {MAX_DIMENSION_LIMIT}"
        raise ValueError(msg)
    _validate_palette(palette)
    rgb = _decode_rgb(data)
    labels = classify_pixels(rgb, palette)
    src_h, src_w = labels.shape
    scale = max_dimension / max(src_w, src_h)
    if scale < 1:
        labels = _downscale_mode(labels, max(1, round(src_w * scale)), max(1, round(src_h * scale)))
    return TerrainGrid(labels)


def _decode_rgb(data: bytes) -> NDArray[np.uint8]:
    """Decode an uploaded image to an RGB array (EXIF applied, transparency on white)."""
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("error", Image.DecompressionBombWarning)
            img = Image.open(BytesIO(data), formats=ALLOWED_FORMATS)
        with img:
            width, height = img.size
            if width * height > MAX_SOURCE_PIXELS:
                msg = f"image is too large ({width}x{height})"
                raise MapImageError(msg)
            if img.mode == "F" or img.mode.startswith("I"):
                msg = f"unsupported image mode {img.mode}"
                raise MapImageError(msg)
            oriented = ImageOps.exif_transpose(img)
            rgb_img = _to_rgb(oriented)
    except MapImageError:
        raise
    except (
        UnidentifiedImageError,
        OSError,
        ValueError,
        SyntaxError,
        EOFError,
        Image.DecompressionBombError,
        Image.DecompressionBombWarning,
    ) as exc:
        msg = "could not decode image"
        raise MapImageError(msg) from exc

    return np.asarray(rgb_img, dtype=np.uint8)


def _to_rgb(img: Image.Image) -> Image.Image:
    """Convert to RGB, compositing any transparency onto white."""
    has_alpha = img.mode in {"RGBA", "LA", "PA"} or "transparency" in img.info
    if not has_alpha:
        return img.convert("RGB")
    rgba = img.convert("RGBA")
    background = Image.new("RGBA", rgba.size, (255, 255, 255, 255))
    return Image.alpha_composite(background, rgba).convert("RGB")


_SUGGEST_SIDE = 160  # the picture is sampled down to about this many pixels across
_SUGGEST_LEVELS = 16  # colours closer than 256 / this are counted as one
_SUGGEST_MIN_SHARE = 0.02  # a colour must cover this much of the picture to be suggested


def suggest_palette(data: bytes) -> dict[str, str]:
    """Colours for the terrains a picture seems to use: ``{"water": "#rrggbb", ...}``.

    Pixels are grouped into coarse colour buckets; each bucket covering at least a fiftieth of
    the picture goes to the terrain whose default colour is nearest, and a terrain keeps its
    largest bucket's mean colour. Terrains no bucket suggests are left out (they keep the
    default). A starting point for the DM to edit, not a classification.
    """
    rgb = _decode_rgb(data)
    step = max(1, max(rgb.shape[:2]) // _SUGGEST_SIDE)
    pixels = rgb[::step, ::step].reshape(-1, 3).astype(np.int32)
    width = 256 // _SUGGEST_LEVELS
    keys = (pixels // width) @ np.array([_SUGGEST_LEVELS**2, _SUGGEST_LEVELS, 1])
    defaults = sorted(DEFAULT_PALETTE)
    centres = np.array([DEFAULT_PALETTE[t] for t in defaults], dtype=np.int32)
    best: dict[Terrain, tuple[int, tuple[int, int, int]]] = {}
    for key in np.unique(keys):
        members = pixels[keys == key]
        if len(members) < _SUGGEST_MIN_SHARE * len(pixels):
            continue
        mean = members.mean(axis=0)
        nearest = defaults[int(((centres - mean) ** 2).sum(axis=1).argmin())]
        if nearest not in best or len(members) > best[nearest][0]:
            best[nearest] = (len(members), (int(mean[0]), int(mean[1]), int(mean[2])))
    return {t.name.lower(): f"#{r:02x}{g:02x}{b:02x}" for t, (_, (r, g, b)) in sorted(best.items())}
