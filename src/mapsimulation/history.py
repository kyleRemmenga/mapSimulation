"""Per-people history logs, derived from the event list (never stored separately)."""

from mapsimulation.model import Event, EventKind


def people_log(events: tuple[Event, ...], people_id: str) -> tuple[Event, ...]:
    """Chronological events involving ``people_id`` (stable for equal times)."""
    mine = [e for e in events if people_id in e.actors]
    return tuple(sorted(mine, key=lambda e: e.time))


def homelands(events: tuple[Event, ...]) -> dict[str, int]:
    """Homeland region of every founded people, taken from its founding event."""
    return {
        e.actors[0]: e.region
        for e in events
        if e.kind == EventKind.FOUNDING and e.region is not None and e.actors
    }
