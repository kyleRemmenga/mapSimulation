"""A DM's project: map image + config + peoples + history events.

Invariants enforced on construction: unique people ids, unique event ids, every event
actor exists. Region references (``home_region``, ``Event.region``) depend on the
generated map, so they are checked by ``region_map()`` rather than at construction.
"""

from dataclasses import dataclass, field, replace
from typing import Any

from pydantic import ValidationError

from mapsimulation.mapgrid import MapImageError, TerrainGrid, grid_from_image_bytes
from mapsimulation.model import Event, People, ProjectConfig, RegionName
from mapsimulation.names import anchor_for, orphaned, resolve_names, resolve_region
from mapsimulation.regions import RegionMap, build_regions


class ProjectError(ValueError):
    """A project is malformed, inconsistent, or cannot be loaded/saved."""


@dataclass(frozen=True)
class Project:
    config: ProjectConfig
    map_bytes: bytes
    peoples: tuple[People, ...] = ()
    events: tuple[Event, ...] = ()
    # Memoised derived data. The project is immutable, so these never go stale; ``replace()``
    # creates a fresh (empty) cache for the new project.
    _derived: dict[str, Any] = field(
        default_factory=dict[str, Any], init=False, repr=False, compare=False
    )

    def __post_init__(self) -> None:
        # Normalise containers so the "frozen" project cannot be mutated through caller-held lists.
        object.__setattr__(self, "peoples", tuple(self.peoples))
        object.__setattr__(self, "events", tuple(self.events))
        object.__setattr__(self, "map_bytes", bytes(self.map_bytes))
        people_ids = [p.id for p in self.peoples]
        if len(set(people_ids)) != len(people_ids):
            msg = "duplicate people ids"
            raise ProjectError(msg)
        event_ids = [e.id for e in self.events]
        if len(set(event_ids)) != len(event_ids):
            msg = "duplicate event ids"
            raise ProjectError(msg)
        known = set(people_ids)
        for event in self.events:
            unknown = [a for a in event.actors if a not in known]
            if unknown:
                shown = ", ".join(unknown[:5]) + (" ..." if len(unknown) > 5 else "")
                msg = f"event {event.id} references unknown peoples: {shown}"
                raise ProjectError(msg)

    def ordered_events(self) -> tuple[Event, ...]:
        """Events in chronological order (stable for equal times).

        File/list order is *not* guaranteed chronological (DMs hand-edit), so consumers
        must use this rather than ``events`` when order matters.
        """
        return tuple(sorted(self.events, key=lambda e: e.time))

    def terrain_grid(self) -> TerrainGrid:
        """Auto-detected terrain with the DM's corrections applied (computed once)."""
        if "grid" not in self._derived:
            self._derived["grid"] = self._build_terrain_grid()
        grid: TerrainGrid = self._derived["grid"]
        return grid

    def _build_terrain_grid(self) -> TerrainGrid:
        try:
            grid = grid_from_image_bytes(self.map_bytes, max_dimension=self.config.max_dimension)
            overrides = {(o.x, o.y): o.terrain for o in self.config.terrain_overrides}
            return grid.with_overrides(overrides)
        except (MapImageError, IndexError) as exc:
            raise ProjectError(str(exc)) from exc

    def region_map(self) -> RegionMap:
        """Regions for this project, checking that peoples/events point at real regions.

        Computed once per project; a changed project (seed, map, ...) is a new object.
        """
        if "regions" not in self._derived:
            self._derived["regions"] = self._build_region_map()
        regions: RegionMap = self._derived["regions"]
        return regions

    def _build_region_map(self) -> RegionMap:
        regions = build_regions(
            self.terrain_grid(),
            seed=self.config.seed,
            target_cells_per_region=self.config.target_cells_per_region,
        )
        count = len(regions.regions)
        for people in self.peoples:
            if people.home_region is not None and people.home_region >= count:
                msg = f"people {people.id} has home_region {people.home_region} (map has {count})"
                raise ProjectError(msg)
        for event in self.events:
            if event.region is not None and event.region >= count:
                msg = f"event {event.id} has region {event.region} (map has {count})"
                raise ProjectError(msg)
        return regions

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
        return replace(self, config=replace(self.config, region_names=kept))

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
            raise ProjectError(str(exc)[:300]) from exc
        return replace(self, peoples=peoples)

    def _with_name(self, regions: RegionMap, region: int, entry: RegionName) -> "Project":
        kept = self._names_except(regions, region)
        try:
            config = replace(self.config, region_names=(*kept, entry))
        except ValidationError as exc:
            msg = "too many region names; reset some or remove orphaned ones"
            raise ProjectError(msg) from exc
        return replace(self, config=config)

    def _names_except(self, regions: RegionMap, region: int) -> tuple[RegionName, ...]:
        return tuple(o for o in self.config.region_names if resolve_region(regions, o) != region)


def _entry(x: int, y: int, name: str) -> RegionName:
    try:
        return RegionName(x=x, y=y, name=name)
    except ValueError as exc:  # pydantic's ValidationError: empty name, control characters, ...
        raise ProjectError(str(exc)[:300]) from exc
