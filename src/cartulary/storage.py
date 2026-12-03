"""Project folders on disk.

Layout (fixed names; nothing from a project's contents ever becomes a path)::

    <dir>/project.json              schema_version, map_file, config, peoples, events, layout
    <dir>/map-<sha256[:12]>.<ext>   the original uploaded image (png/jpg/webp/gif/bmp)

``project.json`` is the single commit point. The map is content-addressed and written
first under a new name; ``project.json`` is then swapped in atomically (temp file +
rename); only afterwards are superseded map files removed. A crash at any step leaves
either the complete old project or the complete new one, never a mix, and stray extra
map files are harmless. Concurrent writers to one folder are not supported.

Files are created with mode 0600 (private to the owner). Loading is strict: unknown
fields, newer ``schema_version``, symlinks, oversized files, bad JSON (including
NaN/Infinity and pathological nesting), and a map that does not match its recorded hash
are all rejected with ``ProjectError``. Error messages never echo file contents.
"""

import contextlib
import hashlib
import json
import os
import re
import stat
import tempfile
from collections.abc import Callable
from io import BytesIO
from pathlib import Path
from typing import Annotated, Any, cast

from PIL import Image
from pydantic import ConfigDict, Field, StringConstraints, TypeAdapter, ValidationError
from pydantic.dataclasses import dataclass
from pydantic_core import from_json

from cartulary.mapgrid import ALLOWED_FORMATS
from cartulary.model import Event, People, ProjectConfig
from cartulary.project import Project, ProjectError

SCHEMA_VERSION = 11
PROJECT_FILE = "project.json"
MAX_MAP_BYTES = 50 * 1024 * 1024
MAX_JSON_BYTES = 32 * 1024 * 1024
MAX_PEOPLES = 1_000
MAX_EVENTS = 200_000

_EXTENSIONS = {"PNG": "png", "JPEG": "jpg", "WEBP": "webp", "GIF": "gif", "BMP": "bmp"}
_MAP_PATTERN = r"^map-[0-9a-f]{12}\.(png|jpg|webp|gif|bmp)$"
_OUR_MAP = re.compile(_MAP_PATTERN)
_OUR_TEMP = re.compile(r"^\.tmp-[A-Za-z0-9_]+$")
MapFile = Annotated[str, StringConstraints(pattern=_MAP_PATTERN)]
LayoutFingerprint = Annotated[str, StringConstraints(pattern=r"^[0-9a-f]{16}$")]


_TRAIT_MIGRATION = {
    "aggression": ("belligerence", "martial"),
    "expansionism": ("ambition", "seafaring"),
    "diplomacy": ("sociability", "mercantilism", "honor"),
}


# Schema 2 replaced the three traits (aggression, expansionism, diplomacy) with seven axes.
def _migrate_1_to_2(data: dict[str, Any]) -> dict[str, Any]:
    """Map each old trait onto the new axes it used to stand for.

    Stored events are untouched, but the engine reads traits live, so re-simulating a migrated
    project (``resimulate`` edits, ``reroll``) can produce a different future than before.
    """
    peoples: Any = data.get("peoples", [])
    if not isinstance(peoples, list):
        return data  # malformed: strict validation reports it cleanly
    for people in peoples:  # pyright: ignore[reportUnknownVariableType]
        if not isinstance(people, dict):
            continue
        person: dict[str, Any] = people  # pyright: ignore[reportUnknownVariableType]
        for old, new in _TRAIT_MIGRATION.items():
            if old in person:
                value = person.pop(old)
                for axis in new:
                    person[axis] = value
    return data


def _switch_off(data: dict[str, Any], names: tuple[str, ...]) -> None:
    """Set each of ``names`` to 0 in ``config.sim`` unless the file already has it.

    A saved project keeps the rules it was recorded under, so a setting added later starts off
    for it. A file with no ``sim`` block meant all-default settings then, so one is made.
    """
    config: object = data.get("config")
    if not isinstance(config, dict):
        return
    typed = cast("dict[str, Any]", config)  # a parsed JSON object: str keys
    sim: object = typed.get("sim")
    if sim is None:
        sim = typed["sim"] = {}
    if isinstance(sim, dict):
        typed_sim = cast("dict[str, Any]", sim)
        for name in names:
            typed_sim.setdefault(name, 0.0)


# Schema 3 added ``config.layout_version`` (how regions are drawn). Every earlier project keeps its
# classic regions, so its stored region ids stay valid; new projects are made with natural ones.
# The geography effects (land value, barriers, isolation) are switched off for it too.
def _migrate_2_to_3(data: dict[str, Any]) -> dict[str, Any]:
    config: object = data.get("config")
    if isinstance(config, dict):
        cast("dict[str, Any]", config).setdefault("layout_version", 1)
    _switch_off(data, ("land_value", "barrier_effect", "isolation_effect"))
    return data


# Schema 4 added ``sim.place_effect`` (places raise capacity): off for a saved project.
def _migrate_3_to_4(data: dict[str, Any]) -> dict[str, Any]:
    _switch_off(data, ("place_effect",))
    return data


# Schema 5 added ``sim.sea_gap_effect`` (a wider sea is harder to cross): off for a saved project.
def _migrate_4_to_5(data: dict[str, Any]) -> dict[str, Any]:
    _switch_off(data, ("sea_gap_effect",))
    return data


# Schema 6 added ``sim.sea_bridge`` (boats join far-off islands): off for a saved project.
def _migrate_5_to_6(data: dict[str, Any]) -> dict[str, Any]:
    _switch_off(data, ("sea_bridge",))
    return data


# Schema 7 added ``sim.front_strain`` (several wars at once): off for a saved project.
def _migrate_6_to_7(data: dict[str, Any]) -> dict[str, Any]:
    _switch_off(data, ("front_strain",))
    return data


# Schema 8 added ``sim.vassal_chance`` (a defeated people may become a vassal): off when saved.
def _migrate_7_to_8(data: dict[str, Any]) -> dict[str, Any]:
    _switch_off(data, ("vassal_chance",))
    return data


# Schema 9 added ``sim.figure_chance`` and ``sim.figure_effect`` (key figures): off when saved.
def _migrate_8_to_9(data: dict[str, Any]) -> dict[str, Any]:
    _switch_off(data, ("figure_chance", "figure_effect"))
    return data


# Schema 10 added ``sim.scar_effect`` (a meteor may leave lakes and rich ground): off when saved.
def _migrate_9_to_10(data: dict[str, Any]) -> dict[str, Any]:
    _switch_off(data, ("scar_effect",))
    return data


# Schema 11 added ``sim.road_effect`` (a road eases the border it crosses) and the road settings
# in ``config`` (defaulted, so none are needed): the effect is off for a saved project.
def _migrate_10_to_11(data: dict[str, Any]) -> dict[str, Any]:
    _switch_off(data, ("road_effect",))
    return data


# version -> function upgrading a parsed document from that version to the next.
_MIGRATIONS: dict[int, Callable[[dict[str, Any]], dict[str, Any]]] = {
    1: _migrate_1_to_2,
    2: _migrate_2_to_3,
    3: _migrate_3_to_4,
    4: _migrate_4_to_5,
    5: _migrate_5_to_6,
    6: _migrate_6_to_7,
    7: _migrate_7_to_8,
    8: _migrate_8_to_9,
    9: _migrate_9_to_10,
    10: _migrate_10_to_11,
}


@dataclass(frozen=True, config=ConfigDict(extra="forbid", strict=True))
class _ProjectFile:
    schema_version: int
    map_file: MapFile
    config: ProjectConfig
    peoples: Annotated[tuple[People, ...], Field(max_length=MAX_PEOPLES)]
    events: Annotated[tuple[Event, ...], Field(max_length=MAX_EVENTS)]
    layout: LayoutFingerprint | None = None


_ADAPTER = TypeAdapter(_ProjectFile)


def save_project(project: Project, directory: Path) -> None:
    """Write ``project`` into ``directory`` (created if needed), replacing prior contents.

    ``directory`` must be trusted/validated by the caller (e.g. a validated slug joined to
    a fixed root): symlinks in *parent* components are not detected here.
    """
    if directory.is_symlink() or (directory.exists() and not directory.is_dir()):
        msg = f"{directory} is not a usable project directory"
        raise ProjectError(msg)
    if len(project.map_bytes) > MAX_MAP_BYTES:
        msg = "map image is too large"
        raise ProjectError(msg)
    project.terrain_grid()  # refuse to save a project that could not be used when loaded
    digest = hashlib.sha256(project.map_bytes).hexdigest()[:12]
    map_file = f"map-{digest}.{_extension_for(project.map_bytes)}"
    document = _ProjectFile(
        SCHEMA_VERSION, map_file, project.config, project.peoples, project.events, project.layout
    )
    encoded = _ADAPTER.dump_json(document, indent=2)
    if len(encoded) > MAX_JSON_BYTES:  # a file we could not load again would brick the project
        msg = f"the project is too large to save ({len(encoded):,} bytes; limit {MAX_JSON_BYTES:,})"
        raise ProjectError(msg)
    try:
        directory.mkdir(parents=True, exist_ok=True)
        _atomic_write(directory / map_file, project.map_bytes)
        _atomic_write(directory / PROJECT_FILE, encoded)
        _fsync_directory(directory)
        # Committed. Best-effort cleanup of superseded maps and leftover temp files.
        for entry in directory.iterdir():
            stale_map = bool(_OUR_MAP.fullmatch(entry.name)) and entry.name != map_file
            if (stale_map or _OUR_TEMP.fullmatch(entry.name)) and not entry.is_dir():
                with contextlib.suppress(OSError):
                    entry.unlink()
    except OSError as exc:
        msg = f"could not write project: {exc.strerror or 'I/O error'}"
        raise ProjectError(msg) from exc


def load_project(directory: Path) -> Project:
    """Read and validate a project folder; raises ``ProjectError`` on any problem."""
    if directory.is_symlink():
        msg = f"{directory} is not a usable project directory"
        raise ProjectError(msg)
    raw = _read_bounded(directory / PROJECT_FILE, MAX_JSON_BYTES)
    try:
        data = from_json(raw, allow_inf_nan=False)  # Rust parser: bounded nesting, rejects NaN
    except ValueError as exc:
        msg = f"{PROJECT_FILE} is not valid JSON"
        raise ProjectError(msg) from exc
    if not isinstance(data, dict):
        msg = "project file must contain a JSON object"
        raise ProjectError(msg)
    document_data: dict[str, Any] = data  # pyright: ignore[reportUnknownVariableType]
    document_data, migrated = _upgrade(document_data)
    document = _validate(json.dumps(document_data).encode() if migrated else raw)
    map_bytes = _read_bounded(directory / document.map_file, MAX_MAP_BYTES)
    expected = document.map_file.removeprefix("map-")[:12]
    if hashlib.sha256(map_bytes).hexdigest()[:12] != expected:
        msg = "map image does not match the hash recorded in the project"
        raise ProjectError(msg)
    try:
        return Project(
            config=document.config,
            map_bytes=map_bytes,
            peoples=document.peoples,
            events=document.events,
            layout=document.layout,
        )
    except ValueError as exc:  # includes ProjectError
        raise ProjectError(str(exc)[:500]) from exc


def _upgrade(data: dict[str, Any]) -> tuple[dict[str, Any], bool]:
    version = data.get("schema_version")
    if type(version) is not int:
        msg = "missing or invalid schema_version"
        raise ProjectError(msg)
    if version > SCHEMA_VERSION:
        msg = f"file was written by a newer version (schema {version} > {SCHEMA_VERSION})"
        raise ProjectError(msg)
    migrated = version < SCHEMA_VERSION
    while version < SCHEMA_VERSION:
        migrate = _MIGRATIONS.get(version)
        if migrate is None:
            msg = f"unsupported schema_version {version}"
            raise ProjectError(msg)
        data = migrate(data)
        version += 1
        data["schema_version"] = version
    return data, migrated


def _validate(raw: bytes) -> _ProjectFile:
    """JSON-mode strict validation (lists -> tuples, names -> enums, no bool/str coercion)."""
    try:
        return _ADAPTER.validate_json(raw)
    except ValidationError as exc:
        raise ProjectError(_summarize(exc)) from exc


def _summarize(exc: ValidationError) -> str:
    """Short, input-free description: locations and messages only, bounded in size."""
    errors = exc.errors(include_input=False, include_url=False, include_context=False)
    parts = [f"{'.'.join(str(p)[:40] for p in e['loc'])}: {e['msg'][:120]}" for e in errors[:5]]
    more = f" (+{len(errors) - 5} more)" if len(errors) > 5 else ""
    return f"invalid project file: {'; '.join(parts)}{more}"


def _extension_for(data: bytes) -> str:
    """File extension for an already-validated map image (``terrain_grid()`` ran first)."""
    with Image.open(BytesIO(data), formats=ALLOWED_FORMATS) as img:
        return _EXTENSIONS[img.format or ""]


def _read_bounded(path: Path, limit: int) -> bytes:
    """Read a regular, non-symlink file of at most ``limit`` bytes (no check/use race)."""
    try:
        # O_NONBLOCK: opening a FIFO must fail fast, not wait for a writer forever.
        flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
        fd = os.open(path, flags)
    except OSError as exc:
        msg = f"{path.name} is missing or not a regular file"
        raise ProjectError(msg) from exc
    with os.fdopen(fd, "rb") as handle:
        info = os.fstat(handle.fileno())
        if not stat.S_ISREG(info.st_mode):
            msg = f"{path.name} is missing or not a regular file"
            raise ProjectError(msg)
        data = handle.read(limit + 1)
    if len(data) > limit:
        msg = f"{path.name} is too large"
        raise ProjectError(msg)
    return data


def _atomic_write(path: Path, data: bytes) -> None:
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=".tmp-")
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
        Path(tmp).replace(path)
    except BaseException:
        with contextlib.suppress(FileNotFoundError):
            Path(tmp).unlink()
        raise


def _fsync_directory(directory: Path) -> None:
    """Persist the rename itself (best effort; not supported on every platform)."""
    with contextlib.suppress(OSError):
        fd = os.open(directory, os.O_RDONLY)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)


def peek_name(directory: Path) -> str:
    """The project's display name, read without loading its map or history."""
    raw = _read_bounded(directory / PROJECT_FILE, MAX_JSON_BYTES)
    try:
        data = from_json(raw, allow_inf_nan=False)
        name = data["config"]["name"]
    except (ValueError, KeyError, TypeError) as exc:
        msg = f"{PROJECT_FILE} is not a project file"
        raise ProjectError(msg) from exc
    if not isinstance(name, str):
        msg = f"{PROJECT_FILE} is not a project file"
        raise ProjectError(msg)
    return name[:100]


def is_ours(name: str) -> bool:
    """Is this file name one the tool itself creates inside a project folder?"""
    return name == PROJECT_FILE or bool(_OUR_MAP.fullmatch(name)) or bool(_OUR_TEMP.fullmatch(name))
