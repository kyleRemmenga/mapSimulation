"""A DM's project: map image + config + peoples + history events.

Region ids are only meaningful relative to one region layout, so a project that stores ids
(events, chosen homelands) also stores that layout's fingerprint in ``layout`` and can say
whether it still matches (``layout_status``). Changes that affect the layout go through
``modified()``, which refuses to silently orphan the history.

Invariants enforced on construction: unique people ids, unique event ids, every event
actor exists. Region references (``home_region``, ``Event.region``) depend on the
generated map, so they are checked by ``region_map()`` rather than at construction.
"""

import re
from collections.abc import Sequence
from dataclasses import dataclass, field, replace
from typing import TYPE_CHECKING, Any, Literal

import numpy as np
from pydantic import ValidationError

from cartulary.mapgrid import (
    MapImageError,
    TerrainGrid,
    detection_palette,
    grid_from_image_bytes,
    roads_from_image_bytes,
)
from cartulary.model import (
    Event,
    EventKind,
    People,
    ProjectConfig,
    RegionName,
    born_in,
)
from cartulary.names import anchor_for, orphaned, resolve_names, resolve_region
from cartulary.regions import RegionMap, build_regions
from cartulary.roads import apply_edits, road_links
from cartulary.sim.state import SimContext

if TYPE_CHECKING:
    from numpy.typing import NDArray

LayoutStatus = Literal["not-applicable", "unverified", "ok", "changed"]


class ProjectError(ValueError):
    """A project is malformed, inconsistent, or cannot be loaded/saved."""


class SimulationTooLargeError(ProjectError):
    """The requested simulation would take more work than a single run is allowed."""


class EventNotFoundError(ProjectError):
    """No event has the given id."""


@dataclass(frozen=True)
class Project:
    config: ProjectConfig
    map_bytes: bytes
    peoples: tuple[People, ...] = ()
    events: tuple[Event, ...] = ()
    layout: str | None = None  # fingerprint of the layout that stored region ids refer to
    # Memoised derived data. The project is immutable, so these never go stale; ``replace()``
    # creates a fresh (empty) cache for the new project, so use ``evolve()`` for
    # changes that cannot affect the layout.
    _derived: dict[str, Any] = field(
        default_factory=dict[str, Any], init=False, repr=False, compare=False
    )

    def __post_init__(self) -> None:
        # Normalise containers so the "frozen" project cannot be mutated through caller-held lists.
        object.__setattr__(self, "peoples", tuple(self.peoples))
        object.__setattr__(self, "events", tuple(self.events))
        object.__setattr__(self, "map_bytes", bytes(self.map_bytes))
        if self.layout is not None and not re.fullmatch(r"[0-9a-f]{16}", self.layout):
            msg = "layout must be a 16-character hex fingerprint"
            raise ProjectError(msg)
        people_ids = [p.id for p in self.peoples]
        if len(set(people_ids)) != len(people_ids):
            msg = "duplicate people ids"
            raise ProjectError(msg)
        event_ids = [e.id for e in self.events]
        if len(set(event_ids)) != len(event_ids):
            msg = "duplicate event ids"
            raise ProjectError(msg)
        born = tuple(person for person, _, _ in self.born_peoples().values())
        if clash := {p.id for p in born} & set(people_ids):
            msg = f"a people born in the history reuses an existing id: {sorted(clash)[0]}"
            raise ProjectError(msg)
        known = set(people_ids) | {p.id for p in born}
        for event in self.events:
            unknown = [a for a in event.actors if a not in known]
            if unknown:
                shown = ", ".join(unknown[:5]) + (" ..." if len(unknown) > 5 else "")
                msg = f"event {event.id} references unknown peoples: {shown}"
                raise ProjectError(msg)

    def born_peoples(self) -> dict[str, tuple[People, str, float]]:
        """Peoples born in the history: id -> (definition, parent id, year). Computed once."""
        if "born" not in self._derived:
            self._derived["born"] = born_in(self.events)
        born: dict[str, tuple[People, str, float]] = self._derived["born"]
        return born

    def all_peoples(self) -> tuple[People, ...]:
        """The DM's peoples plus those born in the history (splits), which exist only in events."""
        return (*self.peoples, *(person for person, _, _ in self.born_peoples().values()))

    # ---- what editing needs (see ``edit.EditableWorld``) -------------------------------------

    @property
    def start_year(self) -> float:
        return self.config.start_year

    @property
    def end_year(self) -> float:
        return self.config.end_year

    @property
    def seed(self) -> int:
        return self.config.seed

    def edit_context(self) -> SimContext:
        """The simulation inputs an edit replays and re-simulates with (refused while the map layout
        differs from the one the recorded region ids refer to)."""
        if self.layout_status() == "changed":
            msg = (
                "the map layout changed since this history was recorded, so its region numbers no "
                "longer apply; restore the old settings or discard the history before editing"
            )
            raise ProjectError(msg)
        return SimContext(self.region_map(), {p.id: p for p in self.peoples}, self.config.sim)

    def with_events(self, events: Sequence[Event]) -> "Project":
        """This project with a new history, checked, and the layout recorded when region ids first
        enter it."""
        rebuilt = self.evolve(events=tuple(events))
        if self.layout_status() == "not-applicable" and rebuilt.has_region_references():
            # the first region ids to enter this project: record the layout they refer to
            rebuilt = rebuilt.evolve(layout=self.region_map().fingerprint())
        rebuilt.validate_references()
        return rebuilt

    def ordered_events(self) -> tuple[Event, ...]:
        """Events in chronological order (stable for equal times).

        File/list order is *not* guaranteed chronological (DMs hand-edit), so consumers
        must use this rather than ``events`` when order matters.
        """
        return tuple(sorted(self.events, key=lambda e: e.time))

    def is_built(self) -> bool:
        """Are the decoded map and regions already computed (so using them costs nothing)?"""
        return "grid" in self._derived and "regions" in self._derived

    def terrain_grid(self) -> TerrainGrid:
        """Auto-detected terrain with the DM's corrections applied (computed once)."""
        if "grid" not in self._derived:
            self._derived["grid"] = self._build_terrain_grid()
        grid: TerrainGrid = self._derived["grid"]
        return grid

    def _build_terrain_grid(self) -> TerrainGrid:
        try:
            grid = grid_from_image_bytes(
                self.map_bytes,
                max_dimension=self.config.max_dimension,
                palette=detection_palette(self.config.palette),
                keep_rivers=self.config.keep_rivers,
            )
            overrides = {(o.x, o.y): o.terrain for o in self.config.terrain_overrides}
            return grid.with_overrides(overrides)
        except (MapImageError, IndexError) as exc:
            raise ProjectError(str(exc)) from exc

    def region_map(self) -> RegionMap:
        """Regions for this project (with its roads laid over them).

        Computed once per project; a changed project (seed, map, ...) is a new object. The bare
        layout is cached across changes that cannot affect it (``evolve``); the roads are an overlay
        that never changes the layout, so they are added here and are not part of that cache.
        """
        if "roads_map" not in self._derived:
            if "regions" not in self._derived:
                self._derived["regions"] = self._build_region_map()
            bare: RegionMap = self._derived["regions"]
            mask = self.road_mask()
            if mask is None or not mask.any():
                self._derived["roads_map"] = bare
            else:
                self._derived["roads_map"] = replace(bare, roads=road_links(bare.labels, mask))
        regions: RegionMap = self._derived["roads_map"]
        return regions

    def _check_road_edits(self) -> None:
        """Raise ``ProjectError`` if a road edit lies outside the map."""
        if not self.config.road_edits:
            return
        grid = self.terrain_grid()
        for edit in self.config.road_edits:
            if edit.x >= grid.width or edit.y >= grid.height:
                msg = (
                    f"road cell ({edit.x}, {edit.y}) is outside the {grid.width}x{grid.height} map"
                )
                raise ProjectError(msg)

    def road_mask(self) -> "NDArray[np.bool_] | None":
        """The road cells, as a ``[y, x]`` mask on the terrain grid, or ``None`` when there are no
        roads: the picture's (``config.road_color``) with the DM's ``road_edits`` laid over."""
        if "road_mask" not in self._derived:
            self._derived["road_mask"] = self._build_road_mask()
        mask: NDArray[np.bool_] | None = self._derived["road_mask"]
        return mask

    def _build_road_mask(self) -> "NDArray[np.bool_] | None":
        config = self.config
        if config.road_color is None and not config.road_edits:
            return None
        grid = self.terrain_grid()
        try:
            if config.road_color is None:
                mask = np.zeros((grid.height, grid.width), dtype=np.bool_)
            else:
                if "picture_roads" not in self._derived:
                    self._derived["picture_roads"] = roads_from_image_bytes(
                        self.map_bytes,
                        _rgb(config.road_color),
                        max_dimension=config.max_dimension,
                    )
                mask = self._derived["picture_roads"]
            # (an edit off the map is skipped: modified() refuses new ones, but a saved project
            # whose picture is read at another size must stay readable)
            return apply_edits(mask, ((e.x, e.y, e.road) for e in config.road_edits), strict=False)
        except (MapImageError, IndexError, ValueError) as exc:
            raise ProjectError(str(exc)) from exc

    def _build_region_map(self) -> RegionMap:
        return build_regions(
            self.terrain_grid(),
            seed=self.config.seed,
            target_cells_per_region=self.config.target_cells_per_region,
            layout=self.config.layout_version,
        )

    # ---- layout safety --------------------------------------------------------------------

    def has_region_references(self) -> bool:
        """Does anything in the project store a region id (so a layout change would matter)?"""
        return any(p.home_region is not None for p in self.peoples) or any(
            e.region is not None or e.kind != EventKind.NOTE or "{region:" in e.text
            for e in self.events
        )

    def layout_status(self) -> LayoutStatus:
        """How stored region ids relate to the map as it is now.

        ``"not-applicable"``: no ids are stored.  ``"unverified"``: ids are stored but no
        fingerprint was recorded, so they cannot be checked.  ``"ok"``: the layout is the one
        the ids were created against.  ``"changed"``: it is not; the ids no longer apply.
        """
        if not self.has_region_references():
            return "not-applicable"
        if self.layout is None:
            return "unverified"
        return "ok" if self.region_map().fingerprint() == self.layout else "changed"

    def validate_references(self) -> None:
        """Raise ``ProjectError`` unless every stored region id is usable on the current map."""
        if self.layout_status() == "changed":
            msg = (
                "the map layout changed since this project's regions were recorded "
                "(map, seed, region size or terrain corrections were edited); region numbers "
                "no longer apply. Restore the old settings or discard the history."
            )
            raise ProjectError(msg)
        count = len(self.region_map().regions)
        for people in self.peoples:
            if people.home_region is not None and people.home_region >= count:
                msg = f"people {people.id} has home_region {people.home_region} (map has {count})"
                raise ProjectError(msg)
        for event in self.events:
            for region in region_ids(event):
                if region >= count:
                    msg = f"event {event.id} has region {region} (map has {count})"
                    raise ProjectError(msg)

    def modified(
        self,
        *,
        config: ProjectConfig | None = None,
        map_bytes: bytes | None = None,
        discard_history: bool = False,
    ) -> "Project":
        """Return the project with a new config and/or map, guarding the stored history.

        The history is kept when the change leaves the layout the ids were recorded against
        intact (only sim parameters, years or names changed; a terrain tweak that moves no
        border; or settings restored to what they were). Otherwise this raises
        ``ProjectError`` unless ``discard_history=True``, which drops events and chosen
        homelands (their ids would be meaningless) and forgets the fingerprint. That also
        recovers a project that is already out of date (status ``"changed"``).
        """
        candidate = self.evolve(
            config=config or self.config,
            map_bytes=self.map_bytes if map_bytes is None else map_bytes,
        )
        candidate._check_road_edits()  # pyright: ignore[reportPrivateUsage]
        if not self.has_region_references():
            return candidate.evolve(layout=None)  # nothing to protect; drop any stale record
        inputs_changed = _layout_inputs_differ(self, candidate)
        status = self.layout_status()
        if status == "ok" and not inputs_changed:
            return candidate
        if status == "unverified" and not inputs_changed:
            return candidate  # no new damage; still unverifiable
        # (a changed layout version is never waved through: layouts 2 and 3 share their labels, and
        # so their fingerprint, yet differ in which regions touch)
        same_version = candidate.config.layout_version == self.config.layout_version
        if (
            same_version
            and self.layout is not None
            and candidate.region_map().fingerprint() == self.layout
        ):
            return candidate  # unchanged by this edit, or restored to the recorded layout
        if not discard_history:
            msg = (
                "the existing history and homelands refer to a region layout that "
                + (
                    "this change would alter"
                    if status == "ok"
                    else "is already out of date or cannot be verified"
                )
                + "; restore the old settings, or pass discard_history=True to drop them"
            )
            raise ProjectError(msg)
        return candidate.discard_history()

    def discard_history(self) -> "Project":
        """Drop events, chosen homelands and the layout record (the peoples themselves stay)."""
        return self.evolve(
            events=(),
            layout=None,
            peoples=tuple(replace(p, home_region=None) for p in self.peoples),
        )

    def clear_history(self) -> "Project":
        """Drop all events (keeps peoples, their chosen homelands, and the layout record)."""
        return self.evolve(events=(), layout=self.layout if self._homes_chosen() else None)

    def choose_homeland(self, people_id: str, region: int) -> "Project":
        """Set a people's homeland, recording the layout the region id refers to."""
        regions = self.region_map()
        if not 0 <= region < len(regions.regions):
            msg = f"region {region} does not exist (map has {len(regions.regions)})"
            raise ProjectError(msg)
        if people_id not in {p.id for p in self.peoples}:
            msg = f"unknown people {people_id!r}"
            raise ProjectError(msg)
        status = self.layout_status()
        if status == "changed":
            self.validate_references()  # raises with the explanation
        if status == "unverified":
            msg = (
                "the region numbers already in this project cannot be verified against the "
                "current map; discard_history() first, then choose homelands"
            )
            raise ProjectError(msg)
        peoples = tuple(
            replace(p, home_region=region) if p.id == people_id else p for p in self.peoples
        )
        layout = self.layout if status == "ok" else regions.fingerprint()
        return self.evolve(peoples=peoples, layout=layout)

    def evolve(self, **changes: Any) -> "Project":
        """``dataclasses.replace`` that reuses the (expensive) terrain/region caches whenever the
        change cannot affect the layout."""
        new = replace(self, **changes)
        if not _layout_inputs_differ(self, new):
            for key in ("grid", "regions"):
                if key in self._derived:
                    new._derived[key] = self._derived[key]
            if (self.map_bytes, self.config.max_dimension, self.config.road_color) == (
                new.map_bytes,
                new.config.max_dimension,
                new.config.road_color,
            ) and "picture_roads" in self._derived:
                new._derived["picture_roads"] = self._derived["picture_roads"]
        return new

    def _homes_chosen(self) -> bool:
        return any(p.home_region is not None for p in self.peoples)

    # ---- names (DM-editable; the project is immutable, so edits return a new Project) ------

    def region_names(self, regions: RegionMap | None = None) -> tuple[str, ...]:
        """Display name of every region (index == region id): DM names over generated ones."""
        if regions is not None:
            return resolve_names(regions, self.config.seed, self.config.region_names)
        if "names" not in self._derived:
            self._derived["names"] = self.region_names(self.region_map())
        names: tuple[str, ...] = self._derived["names"]
        return names

    def orphaned_region_names(self) -> tuple[RegionName, ...]:
        """DM names whose map spot is no longer land (kept, but naming nothing right now)."""
        return orphaned(self.region_map(), self.config.region_names)

    def rename_region(
        self, region: int, name: str, *, regions: RegionMap | None = None
    ) -> "Project":
        """Name ``region``. Ids are layout-specific; prefer ``rename_region_at`` from a UI."""
        regions = regions or self.region_map()
        if not 0 <= region < len(regions.regions):
            msg = f"region {region} does not exist (map has {len(regions.regions)})"
            raise ProjectError(msg)
        x, y = anchor_for(regions, region)
        return self._with_name(regions, region, _entry(x, y, name))

    def rename_region_at(self, x: int, y: int, name: str) -> "Project":
        """Name the region covering map cell ``(x, y)`` (what a click on the map gives you)."""
        regions = self.region_map()
        here = (
            regions.region_at(x, y) if 0 <= x < regions.width and 0 <= y < regions.height else None
        )
        if here is None:
            msg = f"({x}, {y}) is not on land"
            raise ProjectError(msg)
        return self._with_name(regions, here.id, _entry(x, y, name))

    def reset_region_name(self, region: int, *, regions: RegionMap | None = None) -> "Project":
        """Drop the DM's name for ``region``, restoring its generated name."""
        regions = regions or self.region_map()
        kept = self._names_except(regions, region)
        return self.evolve(config=replace(self.config, region_names=kept))

    def reset_region_name_at(self, x: int, y: int) -> "Project":
        regions = self.region_map()
        here = (
            regions.region_at(x, y) if 0 <= x < regions.width and 0 <= y < regions.height else None
        )
        if here is None:
            msg = f"({x}, {y}) is not on land"
            raise ProjectError(msg)
        return self.reset_region_name(here.id, regions=regions)

    def rename_people(self, people_id: str, name: str) -> "Project":
        """Rename a people; log lines that mention it pick up the new name."""
        if people_id not in {p.id for p in self.peoples}:
            msg = f"unknown people {people_id!r}"
            raise ProjectError(msg)
        try:
            peoples = tuple(replace(p, name=name) if p.id == people_id else p for p in self.peoples)
        except ValueError as exc:
            raise ProjectError(short_error(exc)) from exc
        return self.evolve(peoples=peoples)

    def _with_name(self, regions: RegionMap, region: int, entry: RegionName) -> "Project":
        kept = self._names_except(regions, region)
        try:
            config = replace(self.config, region_names=(*kept, entry))
        except ValidationError as exc:
            msg = "too many region names; reset some or remove orphaned ones"
            raise ProjectError(msg) from exc
        return self.evolve(config=config)

    def _names_except(self, regions: RegionMap, region: int) -> tuple[RegionName, ...]:
        return tuple(o for o in self.config.region_names if resolve_region(regions, o) != region)


def short_error(exc: Exception) -> str:
    """A validation message without the offending input (which could be echoed back to a client)."""
    if isinstance(exc, ValidationError):
        errors = exc.errors(include_input=False, include_url=False, include_context=False)
        return "; ".join(f"{'.'.join(str(p) for p in e['loc'])}: {e['msg']}" for e in errors[:4])
    return "invalid value"


def _entry(x: int, y: int, name: str) -> RegionName:
    try:
        return RegionName(x=x, y=y, name=name)
    except ValueError as exc:  # pydantic's ValidationError: empty name, control characters, ...
        raise ProjectError(short_error(exc)) from exc


def _rgb(color: str) -> tuple[int, int, int]:
    """``(r, g, b)`` of a ``#rrggbb`` colour."""
    return int(color[1:3], 16), int(color[3:5], 16), int(color[5:7], 16)


def _layout_inputs_differ(a: Project, b: Project) -> bool:
    """Could ``b``'s region layout differ from ``a``'s? (Cheap, conservative check.)"""

    def inputs(p: Project) -> tuple[object, ...]:
        c = p.config
        return (
            p.map_bytes,
            c.seed,
            c.target_cells_per_region,
            c.layout_version,
            c.max_dimension,
            c.keep_rivers,
            c.terrain_overrides,
            tuple(sorted(c.palette.items())),
        )

    return inputs(a) != inputs(b)


_PAYLOAD_REGION_KEYS = ("regions", "lost_regions", "regions_taken")


def region_ids(event: Event) -> list[int]:
    """Every region id an event refers to: its epicentre/location and the ids in its payload."""
    found = [event.region] if event.region is not None else []
    for key in _PAYLOAD_REGION_KEYS:
        value = event.payload.get(key)
        if isinstance(value, list):
            found.extend(v for v in value if isinstance(v, int) and not isinstance(v, bool))
    origin = event.payload.get("from_region")
    if isinstance(origin, int) and not isinstance(origin, bool):
        found.append(origin)
    successors = event.payload.get("children")  # a collapse lists each successor's regions
    if isinstance(successors, list):
        for entry in successors:
            listed = entry.get("regions") if isinstance(entry, dict) else None
            if isinstance(listed, list):
                found.extend(v for v in listed if isinstance(v, int) and not isinstance(v, bool))
    return found
