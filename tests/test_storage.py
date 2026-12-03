import hashlib
import json
import os
from collections.abc import Callable
from io import BytesIO
from pathlib import Path
from typing import Any

import pytest
from PIL import Image

from cartulary import storage
from cartulary.mapgrid import DEFAULT_PALETTE, Terrain
from cartulary.model import Event, EventKind, People, ProjectConfig, TerrainOverride
from cartulary.project import Project, ProjectError
from cartulary.storage import PROJECT_FILE, load_project, save_project

Mutator = Callable[[dict[str, Any]], object]


def image_bytes(fmt: str = "PNG", size: tuple[int, int] = (12, 8)) -> bytes:
    img = Image.new("RGB", size, DEFAULT_PALETTE[Terrain.PLAINS])
    for x in range(size[0] // 2):  # left half water
        for y in range(size[1]):
            img.putpixel((x, y), DEFAULT_PALETTE[Terrain.WATER])
    buf = BytesIO()
    img.save(buf, format=fmt)
    return buf.getvalue()


def make_project(**overrides: object) -> Project:
    fields: dict[str, object] = {
        "config": ProjectConfig(
            name="Aldoria",
            seed=7,
            target_cells_per_region=10,
            terrain_overrides=(TerrainOverride(x=8, y=2, terrain=Terrain.MOUNTAIN),),
        ),
        "map_bytes": image_bytes(),
        "peoples": (
            People(id="ash", name="Ash Clans", color="#aa3322", belligerence=0.9, home_region=0),
            People(id="reed", name="Reed Folk", origin="generated"),
        ),
        "events": (
            Event(
                id="e1",
                time=3.0,
                kind=EventKind.FOUNDING,
                actors=("ash",),
                region=0,
                text="Founded.",
            ),
            Event(
                id="e2",
                time=40.5,
                kind=EventKind.WAR_DECLARED,
                actors=("ash", "reed"),
                payload={"cause": "border", "levies": [1, 2], "ratio": 0.25},
                pinned=True,
                source="dm",
            ),
        ),
    }
    fields.update(overrides)
    return Project(**fields)  # type: ignore[arg-type]


def read_doc(directory: Path) -> dict[str, Any]:
    doc: dict[str, Any] = json.loads((directory / PROJECT_FILE).read_text())
    return doc


def write_doc(directory: Path, doc: dict[str, Any]) -> None:
    (directory / PROJECT_FILE).write_text(json.dumps(doc))


def map_files(directory: Path) -> list[str]:
    return sorted(p.name for p in directory.iterdir() if p.name.startswith("map-"))


# ---- round trip and layout -------------------------------------------------------------


def test_round_trip(tmp_path: Path) -> None:
    project = make_project()
    save_project(project, tmp_path / "world")
    assert load_project(tmp_path / "world") == project


def test_layout_is_human_readable(tmp_path: Path) -> None:
    project = make_project()
    save_project(project, tmp_path)
    doc = read_doc(tmp_path)
    digest = hashlib.sha256(project.map_bytes).hexdigest()[:12]
    assert doc["schema_version"] == storage.SCHEMA_VERSION
    assert doc["map_file"] == f"map-{digest}.png"
    assert doc["config"]["terrain_overrides"] == [{"x": 8, "y": 2, "terrain": "mountain"}]
    assert doc["peoples"][0]["name"] == "Ash Clans"
    assert doc["events"][1]["kind"] == "war_declared"
    assert sorted(p.name for p in tmp_path.iterdir()) == sorted([PROJECT_FILE, doc["map_file"]])


def test_resave_with_new_map_removes_old_map(tmp_path: Path) -> None:
    save_project(make_project(), tmp_path)
    save_project(make_project(map_bytes=image_bytes("JPEG")), tmp_path)
    assert len(map_files(tmp_path)) == 1
    assert map_files(tmp_path)[0].endswith(".jpg")
    assert load_project(tmp_path).map_bytes == image_bytes("JPEG")


def test_stray_extra_map_files_are_ignored_on_load(tmp_path: Path) -> None:
    project = make_project()
    save_project(project, tmp_path)
    (tmp_path / "map-000000000000.png").write_bytes(b"junk")
    assert load_project(tmp_path) == project


def test_map_must_match_recorded_hash(tmp_path: Path) -> None:
    save_project(make_project(), tmp_path)
    (tmp_path / read_doc(tmp_path)["map_file"]).write_bytes(image_bytes("PNG", (3, 3)))
    with pytest.raises(ProjectError, match="does not match"):
        load_project(tmp_path)


def test_missing_map_file(tmp_path: Path) -> None:
    save_project(make_project(), tmp_path)
    (tmp_path / read_doc(tmp_path)["map_file"]).unlink()
    with pytest.raises(ProjectError, match="missing"):
        load_project(tmp_path)


# ---- crash consistency -----------------------------------------------------------------


@pytest.mark.parametrize("fail_on_call", [1, 2])
def test_crash_mid_save_leaves_the_old_project_loadable(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, fail_on_call: int
) -> None:
    old = make_project()
    save_project(old, tmp_path)
    real_write = storage._atomic_write  # pyright: ignore[reportPrivateUsage]
    calls = 0

    def flaky(path: Path, data: bytes) -> None:
        nonlocal calls
        calls += 1
        if calls == fail_on_call:
            raise OSError("disk full")
        real_write(path, data)

    monkeypatch.setattr(storage, "_atomic_write", flaky)
    new = make_project(map_bytes=image_bytes("JPEG"), config=ProjectConfig(name="Changed"))
    with pytest.raises(ProjectError, match="could not write"):
        save_project(new, tmp_path)
    monkeypatch.undo()
    assert load_project(tmp_path) == old
    save_project(new, tmp_path)  # a retry succeeds and cleans up strays
    assert load_project(tmp_path) == new
    assert len(map_files(tmp_path)) == 1


def test_atomic_write_failure_removes_temp_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def boom(self: Path, target: object) -> None:
        raise OSError("nope")

    monkeypatch.setattr(Path, "replace", boom)
    with pytest.raises(ProjectError):
        save_project(make_project(), tmp_path)
    monkeypatch.undo()
    assert not [p for p in os.listdir(tmp_path) if p.startswith(".tmp-")]


# ---- save-time validation --------------------------------------------------------------


def test_save_rejects_non_image_oversized_and_unusable_projects(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    with pytest.raises(ProjectError):
        save_project(make_project(map_bytes=b"nope"), tmp_path / "a")
    out_of_bounds = ProjectConfig(
        name="w", terrain_overrides=(TerrainOverride(x=900, y=0, terrain=Terrain.SNOW),)
    )
    with pytest.raises(ProjectError, match="outside"):
        save_project(make_project(config=out_of_bounds), tmp_path / "c")
    monkeypatch.setattr(storage, "MAX_MAP_BYTES", 10)
    with pytest.raises(ProjectError, match="too large"):
        save_project(make_project(), tmp_path / "b")


@pytest.mark.parametrize("limit", [60, 4])  # 96px map: warning band at 60, hard error at 4
def test_save_turns_decompression_bomb_into_project_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, limit: int
) -> None:
    project = make_project()
    monkeypatch.setattr(Image, "MAX_IMAGE_PIXELS", limit)
    with pytest.raises(ProjectError):
        save_project(project, tmp_path)


def test_save_rejects_file_or_symlink_as_directory(tmp_path: Path) -> None:
    f = tmp_path / "file"
    f.write_text("x")
    with pytest.raises(ProjectError):
        save_project(make_project(), f)
    real = tmp_path / "real"
    real.mkdir()
    link = tmp_path / "link"
    link.symlink_to(real)
    with pytest.raises(ProjectError):
        save_project(make_project(), link)


def test_save_wraps_os_errors(tmp_path: Path) -> None:
    (tmp_path / PROJECT_FILE).mkdir()  # a directory squatting on the file name
    with pytest.raises(ProjectError, match="could not write"):
        save_project(make_project(), tmp_path)


# ---- hostile / hand-edited files -------------------------------------------------------


def _set(**fields: Any) -> Mutator:
    return lambda d: d.update(fields)


def _set_in(key: str, index: int | None, **fields: Any) -> Mutator:
    def mutate(d: dict[str, Any]) -> None:
        target = d[key] if index is None else d[key][index]
        target.update(fields)

    return mutate


def _drop(key: str) -> Mutator:
    return lambda d: d.pop(key)


def _duplicate_first_event(d: dict[str, Any]) -> None:
    d["events"].append(d["events"][0])


BAD_DOCS: list[tuple[Mutator, str]] = [
    (_set(schema_version=storage.SCHEMA_VERSION + 1), "newer version"),
    (_set(schema_version=0), "unsupported"),
    (_set(schema_version=True), "schema_version"),
    (_drop("schema_version"), "schema_version"),
    (_set(surprise=1), "surprise"),
    (_drop("map_file"), "map_file"),
    (_set(map_file="../../etc/passwd"), "map_file"),
    (_set(map_file="map-abc.png"), "map_file"),
    (_set_in("peoples", 0, belligerence=3), "belligerence"),
    (_set_in("peoples", 0, belligerence="0.5"), "belligerence"),
    (_set_in("peoples", 0, aggression=0.5), "aggression"),
    (_set_in("config", None, terrain_overrides=[{"x": 0, "y": 0, "terrain": "lava"}]), "terrain"),
    (_set_in("events", 0, kind="boom"), "kind"),
    (_set_in("events", 0, region=True), "region"),
    (_set_in("events", 0, actors=["ghost"]), "unknown peoples"),
    (_set_in("events", 0, actors=["ash", "ash"]), "distinct"),
    (_duplicate_first_event, "duplicate event ids"),
]


@pytest.mark.parametrize(("mutate", "match"), BAD_DOCS)
def test_load_rejects_bad_documents(tmp_path: Path, mutate: Mutator, match: str) -> None:
    save_project(make_project(), tmp_path)
    doc = read_doc(tmp_path)
    mutate(doc)
    write_doc(tmp_path, doc)
    with pytest.raises(ProjectError, match=match):
        load_project(tmp_path)


def test_load_rejects_corrupt_missing_and_wrongly_shaped(tmp_path: Path) -> None:
    with pytest.raises(ProjectError, match="missing"):
        load_project(tmp_path)
    save_project(make_project(), tmp_path)
    for content, match in [
        (b"{not json", "not valid JSON"),
        (b"[1, 2]", "JSON object"),
        (b'{"schema_version": 1, "x": NaN}', "not valid JSON"),
        (b"\xff\xfe\x00", "not valid JSON"),
    ]:
        (tmp_path / PROJECT_FILE).write_bytes(content)
        with pytest.raises(ProjectError, match=match):
            load_project(tmp_path)


def test_load_survives_pathological_nesting(tmp_path: Path) -> None:
    save_project(make_project(), tmp_path)
    for depth in (500, 100_000):
        nested = "[" * depth + "]" * depth
        (tmp_path / PROJECT_FILE).write_text(f'{{"schema_version": 1, "x": {nested}}}')
        with pytest.raises(ProjectError):
            load_project(tmp_path)


def test_nan_in_payload_is_rejected_at_load(tmp_path: Path) -> None:
    save_project(make_project(), tmp_path)
    text = (tmp_path / PROJECT_FILE).read_text().replace("0.25", "NaN")
    (tmp_path / PROJECT_FILE).write_text(text)
    with pytest.raises(ProjectError, match="not valid JSON"):
        load_project(tmp_path)


def test_errors_do_not_echo_input_and_are_bounded(tmp_path: Path) -> None:
    save_project(make_project(), tmp_path)
    secret = "TOPSECRET" * 100
    doc = read_doc(tmp_path)
    doc[secret] = 1
    for event in doc["events"]:
        event["bogus_" + secret] = secret
    write_doc(tmp_path, doc)
    with pytest.raises(ProjectError) as info:
        load_project(tmp_path)
    assert "TOPSECRETTOPSECRETTOPSECRETTOPSECRETTOPSECRET" not in str(info.value)
    assert len(str(info.value)) < 1500


def test_unknown_actor_message_is_bounded() -> None:
    ghosts = tuple(f"g{i}" for i in range(40))
    with pytest.raises(ProjectError) as info:
        make_project(events=(Event(id="e", time=0.0, kind=EventKind.NOTE, actors=ghosts),))
    assert len(str(info.value)) < 200


def test_symlinks_are_rejected(tmp_path: Path) -> None:
    project = make_project()
    save_project(project, tmp_path / "p")
    secret = tmp_path / "secret.json"
    secret.write_text(json.dumps({"schema_version": 1}))
    # symlinked project.json
    swapped = tmp_path / "swapped"
    save_project(project, swapped)
    (swapped / PROJECT_FILE).unlink()
    (swapped / PROJECT_FILE).symlink_to(secret)
    with pytest.raises(ProjectError, match="not a regular file"):
        load_project(swapped)
    # symlinked map
    mapdir = tmp_path / "mapdir"
    save_project(project, mapdir)
    name = read_doc(mapdir)["map_file"]
    (mapdir / name).unlink()
    (mapdir / name).symlink_to(tmp_path / "p" / name)
    with pytest.raises(ProjectError, match="not a regular file"):
        load_project(mapdir)
    # symlinked directory
    link = tmp_path / "link"
    link.symlink_to(tmp_path / "p")
    with pytest.raises(ProjectError, match="usable project directory"):
        load_project(link)


def test_load_rejects_non_regular_files_and_oversized(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    save_project(make_project(), tmp_path)
    monkeypatch.setattr(storage, "MAX_JSON_BYTES", 50)
    with pytest.raises(ProjectError, match="too large"):
        load_project(tmp_path)
    monkeypatch.undo()
    (tmp_path / PROJECT_FILE).unlink()
    os.mkfifo(tmp_path / PROJECT_FILE)
    with pytest.raises(ProjectError):
        load_project(tmp_path)


def test_collection_caps(tmp_path: Path) -> None:
    save_project(make_project(), tmp_path)
    assert storage.MAX_PEOPLES == 1_000
    assert storage.MAX_JSON_BYTES == 32 * 1024 * 1024
    doc = read_doc(tmp_path)
    doc["peoples"] = [{"id": f"p{i}", "name": "n"} for i in range(1_001)]
    doc["events"] = []
    write_doc(tmp_path, doc)
    with pytest.raises(ProjectError, match="peoples"):
        load_project(tmp_path)


def test_saved_files_are_private(tmp_path: Path) -> None:
    save_project(make_project(), tmp_path)
    for entry in tmp_path.iterdir():
        assert entry.stat().st_mode & 0o077 == 0


# ---- schema migration hook -------------------------------------------------------------


def test_older_documents_are_migrated(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    project = make_project()
    save_project(project, tmp_path)
    doc = read_doc(tmp_path)
    doc["schema_version"] = 0
    doc["people"] = doc.pop("peoples")  # pretend v0 used the old key

    def migrate_0_to_1(d: dict[str, Any]) -> dict[str, Any]:
        d["peoples"] = d.pop("people")
        return d

    write_doc(tmp_path, doc)
    with pytest.raises(ProjectError, match="unsupported"):
        load_project(tmp_path)
    monkeypatch.setattr(
        storage,
        "_MIGRATIONS",
        {**storage._MIGRATIONS, 0: migrate_0_to_1},  # pyright: ignore[reportPrivateUsage]
    )
    # (the v1 -> v2 trait migration runs after the test's own 0 -> 1 step)
    assert load_project(tmp_path) == project


# ---- project-level behavior ------------------------------------------------------------


def test_project_rejects_inconsistent_references() -> None:
    with pytest.raises(ProjectError, match="duplicate people ids"):
        make_project(peoples=(People(id="a", name="A"), People(id="a", name="B")), events=())
    with pytest.raises(ProjectError, match="unknown peoples"):
        make_project(events=(Event(id="e", time=0, kind=EventKind.NOTE, actors=("nobody",)),))


def test_project_normalises_containers_to_immutable_types() -> None:
    project = make_project(
        peoples=[People(id="a", name="A")],  # type: ignore[arg-type]
        events=[],  # type: ignore[arg-type]
        map_bytes=bytearray(image_bytes()),  # type: ignore[arg-type]
    )
    assert isinstance(project.peoples, tuple)
    assert isinstance(project.events, tuple)
    assert type(project.map_bytes) is bytes


def test_ordered_events_sorts_by_time_and_is_stable() -> None:
    events = (
        Event(id="late", time=50.0, kind=EventKind.NOTE),
        Event(id="b", time=1.0, kind=EventKind.NOTE),
        Event(id="a", time=1.0, kind=EventKind.NOTE),
    )
    project = make_project(peoples=(), events=events)
    assert [e.id for e in project.ordered_events()] == ["b", "a", "late"]
    assert [e.id for e in project.events] == ["late", "b", "a"]  # stored order untouched


def test_terrain_grid_applies_overrides_and_region_map_validates() -> None:
    project = make_project()
    grid = project.terrain_grid()
    assert grid.at(8, 2) == Terrain.MOUNTAIN
    assert grid.at(0, 0) == Terrain.WATER
    regions = project.region_map()
    assert len(regions.regions) >= 1
    assert regions.region_at(0, 0) is None


def test_validate_references_rejects_out_of_range_ids() -> None:
    with pytest.raises(ProjectError, match="home_region"):
        make_project(
            peoples=(People(id="a", name="A", home_region=999),), events=()
        ).validate_references()
    with pytest.raises(ProjectError, match="region 999"):
        make_project(
            peoples=(), events=(Event(id="e", time=0, kind=EventKind.NOTE, region=999),)
        ).validate_references()


def test_undecodable_map_is_a_project_error() -> None:
    with pytest.raises(ProjectError, match="could not decode"):
        make_project(map_bytes=b"junk").terrain_grid()


# ---- schema migration ---------------------------------------------------------------------


def test_a_version_1_project_is_migrated_to_the_seven_axes(tmp_path: Path) -> None:
    save_project(make_project(), tmp_path)
    doc = read_doc(tmp_path)
    doc["schema_version"] = 1
    for person in doc["peoples"]:
        for axis in ("belligerence", "martial", "ambition", "seafaring"):
            person.pop(axis)
        for axis in ("sociability", "mercantilism", "honor"):
            person.pop(axis)
        person.update(aggression=0.9, expansionism=0.2, diplomacy=0.7)
    write_doc(tmp_path, doc)

    loaded = load_project(tmp_path)

    assert loaded.peoples[0].belligerence == loaded.peoples[0].martial == 0.9
    assert loaded.peoples[0].ambition == loaded.peoples[0].seafaring == 0.2
    assert loaded.peoples[0].sociability == 0.7
    assert loaded.peoples[0].mercantilism == loaded.peoples[0].honor == 0.7
    assert loaded.events == make_project().events  # history is never rewritten
    save_project(loaded, tmp_path)  # and the upgraded project saves as the current version
    assert read_doc(tmp_path)["schema_version"] == storage.SCHEMA_VERSION
    assert load_project(tmp_path) == loaded


@pytest.mark.parametrize("peoples", [None, 5, "x", {"a": 1}, [None], [3]])
def test_malformed_peoples_in_an_old_file_fail_cleanly(tmp_path: Path, peoples: object) -> None:
    save_project(make_project(), tmp_path)
    doc = read_doc(tmp_path)
    doc["schema_version"] = 1
    doc["peoples"] = peoples
    write_doc(tmp_path, doc)
    with pytest.raises(ProjectError):
        load_project(tmp_path)


def test_a_version_2_project_keeps_the_classic_region_layout(tmp_path: Path) -> None:
    save_project(make_project(), tmp_path)
    doc = read_doc(tmp_path)
    doc["schema_version"] = 2
    doc["config"].pop("layout_version", None)
    write_doc(tmp_path, doc)

    loaded = load_project(tmp_path)

    assert loaded.config.layout_version == 1  # saved region ids must keep meaning the same cells
    save_project(loaded, tmp_path)
    assert read_doc(tmp_path)["schema_version"] == storage.SCHEMA_VERSION


def test_a_version_2_project_keeps_the_rules_it_was_made_under(tmp_path: Path) -> None:
    save_project(make_project(), tmp_path)
    doc = read_doc(tmp_path)
    doc["schema_version"] = 2
    for name in (
        "land_value",
        "barrier_effect",
        "isolation_effect",
        "place_effect",
        "sea_gap_effect",
        "sea_bridge",
        "front_strain",
        "vassal_chance",
    ):
        doc["config"]["sim"].pop(name, None)
    write_doc(tmp_path, doc)

    sim = load_project(tmp_path).config.sim

    assert (sim.land_value, sim.barrier_effect, sim.isolation_effect) == (0.0, 0.0, 0.0)
    assert sim.place_effect == 0.0
    assert (sim.sea_gap_effect, sim.sea_bridge, sim.front_strain) == (0.0, 0.0, 0.0)


def test_a_version_3_project_keeps_the_capacity_it_was_recorded_with(tmp_path: Path) -> None:
    save_project(make_project(), tmp_path)
    doc = read_doc(tmp_path)
    doc["schema_version"] = 3
    doc["config"]["sim"].pop("place_effect", None)
    write_doc(tmp_path, doc)

    loaded = load_project(tmp_path)

    assert loaded.config.sim.place_effect == 0.0  # (its populations were recorded without places)
    save_project(loaded, tmp_path)
    assert read_doc(tmp_path)["schema_version"] == storage.SCHEMA_VERSION


def test_a_new_project_keeps_the_default_place_effect(tmp_path: Path) -> None:
    save_project(make_project(), tmp_path)
    assert load_project(tmp_path).config.sim.place_effect == 0.2


def test_a_version_4_project_keeps_the_crossings_it_was_recorded_with(tmp_path: Path) -> None:
    save_project(make_project(), tmp_path)
    doc = read_doc(tmp_path)
    doc["schema_version"] = 4
    doc["config"]["sim"].pop("sea_gap_effect", None)
    write_doc(tmp_path, doc)

    assert load_project(tmp_path).config.sim.sea_gap_effect == 0.0


def test_a_version_5_project_keeps_the_links_it_was_recorded_with(tmp_path: Path) -> None:
    save_project(make_project(), tmp_path)
    doc = read_doc(tmp_path)
    doc["schema_version"] = 5
    doc["config"]["sim"].pop("sea_bridge", None)
    write_doc(tmp_path, doc)

    assert load_project(tmp_path).config.sim.sea_bridge == 0.0


def test_a_version_6_project_keeps_its_one_war_at_a_time(tmp_path: Path) -> None:
    save_project(make_project(), tmp_path)
    doc = read_doc(tmp_path)
    doc["schema_version"] = 6
    doc["config"]["sim"].pop("front_strain", None)
    write_doc(tmp_path, doc)

    assert load_project(tmp_path).config.sim.front_strain == 0.0


def test_a_version_7_project_keeps_its_land_taking_victories(tmp_path: Path) -> None:
    save_project(make_project(), tmp_path)
    doc = read_doc(tmp_path)
    doc["schema_version"] = 7
    doc["config"]["sim"].pop("vassal_chance", None)
    write_doc(tmp_path, doc)

    assert load_project(tmp_path).config.sim.vassal_chance == 0.0


def test_a_version_8_project_keeps_its_ordinary_rulers(tmp_path: Path) -> None:
    save_project(make_project(), tmp_path)
    doc = read_doc(tmp_path)
    doc["schema_version"] = 8
    for name in ("figure_chance", "figure_effect"):
        doc["config"]["sim"].pop(name, None)
    write_doc(tmp_path, doc)

    sim = load_project(tmp_path).config.sim

    assert (sim.figure_chance, sim.figure_effect) == (0.0, 0.0)


def test_a_version_9_project_keeps_its_meteors_without_scars(tmp_path: Path) -> None:
    save_project(make_project(), tmp_path)
    doc = read_doc(tmp_path)
    doc["schema_version"] = 9
    doc["config"]["sim"].pop("scar_effect", None)
    write_doc(tmp_path, doc)

    assert load_project(tmp_path).config.sim.scar_effect == 0.0


def test_a_version_10_project_keeps_its_borders_without_roads(tmp_path: Path) -> None:
    save_project(make_project(), tmp_path)
    doc = read_doc(tmp_path)
    doc["schema_version"] = 10
    doc["config"]["sim"].pop("road_effect", None)
    write_doc(tmp_path, doc)

    project = load_project(tmp_path)

    assert project.config.sim.road_effect == 0.0
    assert project.config.road_color is None
    assert project.config.road_edits == ()


def test_an_old_file_with_no_sim_block_gets_every_later_setting_switched_off(
    tmp_path: Path,
) -> None:
    save_project(make_project(), tmp_path)
    doc = read_doc(tmp_path)
    doc["schema_version"] = 2
    doc["config"].pop("layout_version", None)
    doc["config"].pop("sim", None)
    write_doc(tmp_path, doc)

    sim = load_project(tmp_path).config.sim

    assert (sim.land_value, sim.barrier_effect, sim.isolation_effect) == (0.0, 0.0, 0.0)
    assert (sim.place_effect, sim.sea_gap_effect, sim.sea_bridge) == (0.0, 0.0, 0.0)
    assert (sim.front_strain, sim.vassal_chance) == (0.0, 0.0)
    assert (sim.figure_chance, sim.figure_effect) == (0.0, 0.0)
    assert sim.scar_effect == 0.0
    assert sim.road_effect == 0.0
