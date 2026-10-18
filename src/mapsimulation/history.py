"""Per-people history logs, derived from the event list (never stored separately).

Log text refers to peoples and regions by placeholder, ``{people:<id>}`` and
``{region:<number>}``, which are replaced with the *current* names when displayed. Renaming
a people or region therefore updates every log line that mentions it, while the stored text
stays editable: a DM can write plain prose, or use the placeholders too.
"""

import math
import re
from collections.abc import Mapping, Sequence

from mapsimulation.model import Event, EventKind
from mapsimulation.project import Project


def people_log(events: tuple[Event, ...], people_id: str) -> tuple[Event, ...]:
    """Chronological events involving ``people_id`` (stable for equal times)."""
    mine = [e for e in events if people_id in e.actors]
    return tuple(sorted(mine, key=lambda e: e.time))


# Kinds that mark a turning point in a people's story; expansions, trade and the like are routine.
_KEY_KINDS = frozenset(
    {
        EventKind.FOUNDING,
        EventKind.WAR_DECLARED,
        EventKind.WAR_ENDED,
        EventKind.ALLIANCE,
        EventKind.SPLIT,
        EventKind.COLLAPSE,
        EventKind.EXTINCTION,
    }
)
_KEY_SEVERITY = 0.5  # a disaster this severe (0..1) belongs in the highlights


def is_key_event(event: Event) -> bool:
    """Is ``event`` a highlight of the story of the peoples it names?"""
    if event.kind in _KEY_KINDS:
        return True
    if event.kind == EventKind.TREATY_BROKEN:
        return event.payload.get("reason") == "betrayal"
    if event.kind == EventKind.SUCCESSION:
        return event.payload.get("reason") == "usurpation"  # (the others have their own section)
    if event.kind == EventKind.CULTURE:
        return event.payload.get("reason") == "drift"  # founding and birth are routine
    if event.kind == EventKind.PLACE:  # the founding of a capital or holy site, or any fall
        place = event.payload.get("place")
        kind = place.get("kind") if isinstance(place, dict) else None
        return event.payload.get("action") == "fall" or kind in ("capital", "holy_site")
    if event.kind == EventKind.FAITH:  # a schism, or a faith forced on the conquered
        return event.payload.get("action") == "schism" or event.payload.get("via") == "conquest"
    if event.kind == EventKind.DISASTER:
        severity = event.payload.get("severity")
        return (
            isinstance(severity, int | float)
            and not isinstance(severity, bool)
            and severity >= _KEY_SEVERITY
        )
    return False


def key_events(events: tuple[Event, ...], people_id: str) -> tuple[Event, ...]:
    """The highlights of ``people_id``'s log: founding, wars and their outcomes, treaties and
    betrayals, upheaval, great disasters and the end (in time order)."""
    return tuple(e for e in people_log(events, people_id) if is_key_event(e))


_REGION_LISTS = ("regions", "lost_regions", "regions_taken")  # payload lists of region numbers


def touches_region(event: Event, region: int) -> bool:
    """Does ``event`` concern ``region``?

    True for an event placed there (founding, expansion, a disaster's epicentre), one whose
    payload names it (hit, lost, ruined or conquered by a war, or the shore a voyage left
    from), and any entry whose text refers to it as ``{region:<number>}``.
    """
    if event.region == region:
        return True
    payload = event.payload
    for key in _REGION_LISTS:
        listed = payload.get(key)
        if isinstance(listed, list) and region in listed:
            return True
    if payload.get("from_region") == region:
        return True
    successors = payload.get("children")
    if isinstance(successors, list):
        for entry in successors:
            listed = entry.get("regions") if isinstance(entry, dict) else None
            if isinstance(listed, list) and region in listed:
                return True
    ruins = payload.get("ruins")
    if isinstance(ruins, dict) and str(region) in ruins:
        return True
    return f"{{region:{region}}}" in event.text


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
    peoples = {p.id: p.name for p in project.all_peoples()}
    return tuple(render_text(e.text, peoples=peoples, regions=names) for e in chosen)


def format_year(time: float) -> str:
    """ "Year 12" or "12 BE" (before the epoch), whole years; matches the browser UI."""
    year = math.floor(time)
    return f"{-year} BE" if year < 0 else f"Year {year}"


def _line(text: str) -> str:
    """One display line: DM text may hold newlines, which would break a Markdown list item."""
    return " ".join(text.split())


def export_markdown(project: Project) -> str:
    """The whole history as Markdown: a chronicle, then one section per people.

    Every line is the current display text (names resolved), so the export matches the UI.
    """
    ordered = project.ordered_events()
    texts = dict(zip((e.id for e in ordered), render_events(project, ordered), strict=True))
    lines = [f"# {_line(project.config.name)}", "", "## Chronicle", ""]
    lines += [f"- **{format_year(e.time)}** — {_line(texts[e.id])}" for e in ordered] or [
        "_No history yet._"
    ]
    for people in project.all_peoples():
        lines += ["", f"## {_line(people.name)}", ""]
        log = people_log(ordered, people.id)
        lines += [f"- **{format_year(e.time)}** — {_line(texts[e.id])}" for e in log] or [
            "_Nothing recorded._"
        ]
    return "\n".join(lines) + "\n"
