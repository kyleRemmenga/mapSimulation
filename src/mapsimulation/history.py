"""Per-people history logs, derived from the event list (never stored separately).

Log text refers to peoples and regions by placeholder, ``{people:<id>}`` and
``{region:<number>}``, which are replaced with the *current* names when displayed. Renaming
a people or region therefore updates every log line that mentions it, while the stored text
stays editable: a DM can write plain prose, or use the placeholders too.
"""

import re
from collections.abc import Mapping, Sequence

from mapsimulation.model import Event, EventKind
from mapsimulation.project import Project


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


_PLACEHOLDER = re.compile(r"\{(people|region):([A-Za-z0-9_-]{1,40})\}")


def render_text(text: str, *, peoples: Mapping[str, str], regions: Sequence[str]) -> str:
    """Replace ``{people:id}`` / ``{region:n}`` with names. Unknown references stay readable."""

    def replacement(match: re.Match[str]) -> str:
        kind, key = match.groups()
        if kind == "people":
            return peoples.get(key, key)
        if key.isdecimal() and int(key) < len(regions):
            return regions[int(key)]
        return f"region {key}"

    return _PLACEHOLDER.sub(replacement, text)


def render_events(project: Project, events: Sequence[Event] | None = None) -> tuple[str, ...]:
    """Display text for each event (default: all of the project's, in stored order)."""
    chosen = project.events if events is None else events
    # Resolving region names costs a region-map build; skip it when no text needs them. If the
    # layout changed since the history was written, region numbers no longer point at the same
    # places, so show plain numbers rather than the wrong names.
    needs_regions = any("{region:" in e.text for e in chosen)
    trustworthy = needs_regions and project.layout_status() != "changed"
    names = project.region_names() if trustworthy else ()
    peoples = {p.id: p.name for p in project.peoples}
    return tuple(render_text(e.text, peoples=peoples, regions=names) for e in chosen)
