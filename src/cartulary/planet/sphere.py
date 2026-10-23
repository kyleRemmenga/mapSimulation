"""A sphere tiled with near-equal cells: the vertices of a subdivided icosahedron.

At ``frequency`` f there are ``10 f^2 + 2`` cells: 12 with five neighbours (the icosahedron's
corners) and the rest with six. Positions are unit vectors; ``weight`` is each cell's share of
the surface relative to the mean (about 0.9 to 1.3), from the triangles around it. Everything is
exact integer or float arithmetic in a fixed order, so a given frequency always gives the same
sphere.
"""

import math
from dataclasses import dataclass

import numpy as np
from numpy.typing import NDArray

MIN_FREQUENCY = 2
MAX_FREQUENCY = 128  # 163,842 cells
# Straight subdivision makes cells near a face's corners (the icosahedron's) about half the area of
# those mid-face. Raising the barycentric coordinates to this power before projecting evens them
# out: cell areas then lie within about 15% of the mean for the frequencies used in practice.
_AREA_WARP = 0.92


@dataclass(frozen=True, eq=False)
class Sphere:
    frequency: int
    points: NDArray[np.float64]  # (cells, 3) unit vectors
    neighbors: tuple[tuple[int, ...], ...]  # sorted ids of the cells sharing an edge
    weight: NDArray[np.float64]  # (cells,) surface share relative to the mean

    @property
    def count(self) -> int:
        return int(self.points.shape[0])

    @property
    def latitude(self) -> NDArray[np.float64]:
        """Degrees north of the equator."""
        return np.degrees(np.arcsin(np.clip(self.points[:, 2], -1.0, 1.0)))

    @property
    def longitude(self) -> NDArray[np.float64]:
        """Degrees east of the prime meridian, -180 to 180."""
        return np.degrees(np.arctan2(self.points[:, 1], self.points[:, 0]))


def _icosahedron() -> tuple[NDArray[np.float64], list[tuple[int, int, int]]]:
    phi = (1.0 + math.sqrt(5.0)) / 2.0
    raw = [
        (-1, phi, 0), (1, phi, 0), (-1, -phi, 0), (1, -phi, 0),
        (0, -1, phi), (0, 1, phi), (0, -1, -phi), (0, 1, -phi),
        (phi, 0, -1), (phi, 0, 1), (-phi, 0, -1), (-phi, 0, 1),
    ]  # fmt: skip
    corners = np.array(raw, dtype=np.float64)
    corners /= np.linalg.norm(corners, axis=1)[:, None]
    faces = [
        (0, 11, 5), (0, 5, 1), (0, 1, 7), (0, 7, 10), (0, 10, 11),
        (1, 5, 9), (5, 11, 4), (11, 10, 2), (10, 7, 6), (7, 1, 8),
        (3, 9, 4), (3, 4, 2), (3, 2, 6), (3, 6, 8), (3, 8, 9),
        (4, 9, 5), (2, 4, 11), (6, 2, 10), (8, 6, 7), (9, 8, 1),
    ]  # fmt: skip
    return corners, faces


def make_sphere(frequency: int) -> Sphere:
    """The sphere with ``10 f^2 + 2`` cells for ``frequency`` f (2 to ``MAX_FREQUENCY``)."""
    if not MIN_FREQUENCY <= frequency <= MAX_FREQUENCY:
        msg = f"frequency must be between {MIN_FREQUENCY} and {MAX_FREQUENCY}"
        raise ValueError(msg)
    corners, faces = _icosahedron()
    # Rotate so corner 0 is the north pole (z axis): a planet's poles are then single cells.
    z = corners[0]
    axis = np.cross(z, (0.0, 0.0, 1.0))
    sin, cos = float(np.linalg.norm(axis)), float(z[2])
    if sin > 1e-12:
        axis = axis / sin
        k = np.array([[0, -axis[2], axis[1]], [axis[2], 0, -axis[0]], [-axis[1], axis[0], 0]])
        rot = np.eye(3) + sin * k + (1 - cos) * (k @ k)
        corners = corners @ rot.T

    index: dict[tuple[int, int, int], int] = {}
    points: list[NDArray[np.float64]] = []
    edges: set[tuple[int, int]] = set()
    triangles: list[tuple[int, int, int]] = []

    def vertex(face: tuple[int, int, int], i: int, j: int) -> int:
        """Cell id of lattice point (i, j) on a face; the third barycentric coordinate is f-i-j."""
        # A point on an edge or at a corner is shared with the next face. It is computed from only
        # the corners that carry weight, in corner order, so both faces get identical floats and
        # the rounded key below can never split one cell in two.
        shares = sorted(
            (corner, steps)
            for corner, steps in zip(face, (frequency - i - j, i, j), strict=True)
            if steps
        )
        # (the lattice is pulled slightly toward the face's corners, which evens out cell areas)
        w = np.array([steps for _, steps in shares], dtype=np.float64) / frequency
        w = w**_AREA_WARP
        w /= w.sum()
        mixed: NDArray[np.float64] = sum(
            (weight * corners[corner] for weight, (corner, _) in zip(w, shares, strict=True)),
            np.zeros(3),
        )
        position: NDArray[np.float64] = mixed / np.linalg.norm(mixed)
        x, y, z = (float(v) for v in position)
        key = (round(x * 1e9), round(y * 1e9), round(z * 1e9))
        found = index.get(key)
        if found is None:
            found = len(points)
            index[key] = found
            points.append(position)
        return found

    for face in faces:
        lattice = {
            (i, j): vertex(face, i, j)
            for i in range(frequency + 1)
            for j in range(frequency + 1 - i)
        }
        for (i, j), here in lattice.items():
            for di, dj in ((1, 0), (0, 1), (1, -1)):
                there = lattice.get((i + di, j + dj))
                if there is not None and there != here:
                    edges.add((min(here, there), max(here, there)))
            right, above = lattice.get((i + 1, j)), lattice.get((i, j + 1))
            if right is not None and above is not None:
                triangles.append((here, right, above))
                corner = lattice.get((i + 1, j + 1))
                if corner is not None:
                    triangles.append((right, above, corner))

    if len(points) != 10 * frequency**2 + 2:  # (a vertex split by rounding: never expected)
        msg = f"could not tile the sphere cleanly at frequency {frequency}"
        raise RuntimeError(msg)
    pts = np.array(points, dtype=np.float64)
    adjacent: list[list[int]] = [[] for _ in range(len(points))]
    for a, b in sorted(edges):
        adjacent[a].append(b)
        adjacent[b].append(a)
    tri = np.array(triangles, dtype=np.intp)
    cross = np.cross(pts[tri[:, 1]] - pts[tri[:, 0]], pts[tri[:, 2]] - pts[tri[:, 0]])
    area = np.linalg.norm(cross, axis=1) / 2.0
    share = np.zeros(len(points))
    for corner in range(3):
        np.add.at(share, tri[:, corner], area / 3.0)
    weight = share / share.mean()
    return Sphere(
        frequency=frequency,
        points=pts,
        neighbors=tuple(tuple(sorted(a)) for a in adjacent),
        weight=weight,
    )
