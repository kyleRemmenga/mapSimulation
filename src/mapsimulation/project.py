"""A DM's project: map image + config + peoples + history events.

Invariants enforced on construction: unique people ids, unique event ids, every event
actor exists. Region references (``home_region``, ``Event.region``) depend on the
generated map, so they are checked by ``region_map()`` rather than at construction.
"""

from dataclasses import dataclass

from mapsimulation.mapgrid import MapImageError, TerrainGrid, grid_from_image_bytes
from mapsimulation.model import Event, People, ProjectConfig
from mapsimulation.regions import RegionMap, build_regions


class ProjectError(ValueError):
    """A project is malformed, inconsistent, or cannot be loaded/saved."""


@dataclass(frozen=True)
class Project:
    config: ProjectConfig
    map_bytes: bytes
    peoples: tuple[People, ...] = ()
    events: tuple[Event, ...] = ()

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
        """Auto-detected terrain with the DM's corrections applied."""
        try:
            grid = grid_from_image_bytes(self.map_bytes, max_dimension=self.config.max_dimension)
            overrides = {(o.x, o.y): o.terrain for o in self.config.terrain_overrides}
            return grid.with_overrides(overrides)
        except (MapImageError, IndexError) as exc:
            raise ProjectError(str(exc)) from exc

    def region_map(self) -> RegionMap:
        """Regions for this project, checking that peoples/events point at real regions."""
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
