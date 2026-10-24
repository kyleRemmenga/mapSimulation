"""Per-people history logs, derived from the event list (never stored separately).

Log text refers to peoples and regions by placeholder, ``{people:<id>}`` and
``{region:<number>}``, which are replaced with the *current* names when displayed. Renaming
a people or region therefore updates every log line that mentions it, while the stored text
stays editable: a DM can write plain prose, or use the placeholders too.
"""

import html
import math
import re
from collections import Counter
from collections.abc import Mapping, Sequence
from typing import Protocol, cast

from cartulary.lore import (
    culture_history,
    epithet_of,
    eras_of,
    faith_history,
    myths_of,
    places_founded,
    rulers_of,
    wars_of,
)
from cartulary.model import Event, EventKind, People
from cartulary.regions import RegionGraph
from cartulary.sim.state import WorldState


class _Dated(Protocol):
    @property
    def name(self) -> str: ...

    @property
    def start_year(self) -> float: ...

    @property
    def end_year(self) -> float: ...


class HistoryWorld(Protocol):
    """What reading a history needs of a world: a flat ``Project`` and a planet both provide it."""

    @property
    def events(self) -> tuple[Event, ...]: ...

    @property
    def config(self) -> _Dated: ...

    def ordered_events(self) -> tuple[Event, ...]: ...

    def all_peoples(self) -> tuple[People, ...]: ...

    def region_names(self) -> tuple[str, ...]:
        """A display name for every region, by region id."""
        ...

    def layout_status(self) -> str:
        """``"changed"`` when the stored region ids no longer match the map."""
        ...

    def region_map(self) -> RegionGraph: ...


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
    if event.kind == EventKind.VASSAL:  # a people bowing, or rising up (a lapse is routine)
        return event.payload.get("action") == "submit" or event.payload.get("reason") == "revolt"
    if event.kind == EventKind.SUCCESSION:
        figure = event.payload.get("figure")
        gifted = isinstance(figure, dict) and figure.get("gift") is not None
        # (a key figure is a highlight; the other rulers have their own section)
        return gifted or event.payload.get("reason") == "usurpation"
    if event.kind == EventKind.CULTURE:
        return event.payload.get("reason") in ("drift", "reform")  # founding and birth are routine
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


_REGION_REF = re.compile(r"\{region:(\d{1,9})\}")


def _numbers(value: object) -> set[int]:
    if not isinstance(value, list):
        return set()
    items = cast("list[object]", value)
    return {n for n in items if isinstance(n, int) and not isinstance(n, bool)}


def event_regions(event: Event) -> set[int]:
    """Every region ``event`` concerns.

    The one it is placed in (founding, expansion, a disaster's epicentre), those its payload names
    (hit, lost, ruined or conquered by a war, or the shore a voyage left from) and any its text
    refers to as ``{region:<number>}``.
    """
    found: set[int] = set()
    if event.region is not None:
        found.add(event.region)
    payload = event.payload
    for key in _REGION_LISTS:
        found |= _numbers(payload.get(key))
    origin = payload.get("from_region")
    if isinstance(origin, int) and not isinstance(origin, bool):
        found.add(origin)
    successors = payload.get("children")
    if isinstance(successors, list):
        for entry in cast("list[object]", successors):
            if isinstance(entry, dict):
                found |= _numbers(cast("dict[str, object]", entry).get("regions"))
    ruins = payload.get("ruins")
    if isinstance(ruins, dict):
        found |= {
            int(k)
            for k in cast("dict[str, object]", ruins)
            if k.isascii() and k.isdecimal() and len(k) <= 9  # (as long as a {region:n} reference)
        }
    found |= {int(m) for m in _REGION_REF.findall(event.text)}
    return found


def touches_region(event: Event, region: int) -> bool:
    """Does ``event`` concern ``region``? (See ``event_regions``.)"""
    return region in event_regions(event)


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


def render_events(project: HistoryWorld, events: Sequence[Event] | None = None) -> tuple[str, ...]:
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


def _span(start: object, end: object) -> str:
    """A span like "Year 3 to Year 40"; open ends read "the present" and "an earlier time"."""
    began = format_year(float(start)) if isinstance(start, int | float) else "an earlier time"
    if isinstance(end, int | float):
        return f"{began} to {format_year(float(end))}"
    return f"{began} to the present"


def _name_of(value: object) -> str:
    if isinstance(value, dict):
        text = cast("Mapping[str, object]", value).get("name")
        return text if isinstance(text, str) else ""
    return ""


def _war_line(war: Mapping[str, object], self_id: str, names: Mapping[str, str]) -> str:
    other = names.get(str(war["against"]), str(war["against"]))
    title = war.get("name")
    head = f"**{title}**" if isinstance(title, str) else f"War with {other}"
    parts = [f"against {other}", _span(war.get("started"), war.get("ended"))]
    cause = war.get("cause_text")
    if isinstance(cause, str):
        parts.append(cause)
    outcome = war.get("outcome")
    winner = war.get("winner")
    if outcome == "extinction":
        parts.append("ended with the fall of a people")
    elif outcome == "stalemate" or (outcome and not winner):
        parts.append("a stalemate")
    elif outcome:
        taken = war.get("regions_taken")
        land = f", {taken} region{'s' if taken != 1 else ''} changed hands" if taken else ""
        parts.append(("victory" if winner == self_id else "defeat") + land)
    commander = _name_of(war.get("commander"))
    if commander:
        parts.append(f"commander {commander}")
    treaty = war.get("treaty")
    if isinstance(treaty, str):
        parts.append(f"sealed by {treaty}")
    battle = _name_of(war.get("battle"))
    if battle:
        parts.append(f"decided at {battle}")
    return f"- {head} — " + "; ".join(parts)


def _people_sections(
    events: tuple[Event, ...],
    people_id: str,
    names: Mapping[str, str],
    region_names: Sequence[str],
    death: float | None,
    deaths: Mapping[str, float],
) -> list[str]:
    """The Rulers, Wars, Culture, Faith and Places sections of one people (empty ones left out)."""
    lines: list[str] = []
    known = epithet_of(events, people_id, death)
    if known:
        lines += ["", f"_Known as {_line(known['epithet'])}: it {_line(known['because'])}._"]

    def add(title: str, items: list[str]) -> None:
        if items:
            lines.extend(["", f"### {title}", "", *items])

    add(
        "Rulers",
        [
            f"- **{r['title']}** — {_span(r['start'], r['end'])}"
            for r in rulers_of(events, people_id, death)
        ],
    )
    add("Wars", [_war_line(w, people_id, names) for w in wars_of(events, people_id, deaths)])
    add(
        "Tales",
        [
            f"- **{_line(str(m['war']))}** ({format_year(float(str(m['year'])))}) — "
            + _line(render_text(str(m["text"]), peoples=names, regions=()))
            for m in myths_of(events, people_id, death)
        ],
    )
    add(
        "Culture",
        [
            f"- **{c['name']}** — {_span(c['start'], c['end'])}"
            + (f" ({c['reason']})" if c["reason"] else "")
            for c in culture_history(events, people_id, death)
        ],
    )
    faith_items: list[str] = []
    for f in faith_history(events, people_id, death):
        tenets = cast("list[object]", f["tenets"]) if isinstance(f["tenets"], list) else []
        listed = f"; tenets: {', '.join(map(str, tenets))}" if tenets else ""
        faith_items.append(f"- **{f['name']}** — {_span(f['start'], f['end'])}{listed}")
    add("Faith", faith_items)
    place_items: list[str] = []
    for place in places_founded(events, people_id):
        region = place["region"]
        where = (
            region_names[region]
            if isinstance(region, int) and 0 <= region < len(region_names)
            else f"region {region}"
        )
        kind = str(place["kind"]).replace("_", " ")
        fate = (
            f", fell {format_year(float(str(place['fell'])))}" if place["fell"] is not None else ""
        )
        founded = format_year(float(str(place["founded"])))
        place_items.append(f"- **{place['name']}** ({kind}, {where}) — founded {founded}{fate}")
    add("Places", place_items)
    return lines


def era_views(project: HistoryWorld) -> list[dict[str, object]]:
    """The history's ages with their legends worded in today's names (see ``lore.eras_of``)."""
    ordered = project.ordered_events()
    peoples = {p.id: p.name for p in project.all_peoples()}
    names = project.region_names() if project.layout_status() != "changed" else ()
    ages = eras_of(ordered, project.config.start_year, project.config.end_year)
    for age in ages:
        legend = age["legend"]
        if isinstance(legend, str):
            age["legend"] = render_text(legend, peoples=peoples, regions=names)
    return ages


def gazetteer(project: HistoryWorld, state: WorldState) -> list[dict[str, object]]:
    """Every region worth a line: named, with its land, who holds it, its places and its past.

    A region is listed when somebody holds it, a place was ever founded in it or the history
    touches it. Sorted by name. ``events`` counts the events that concern it (see
    ``event_regions``). Region numbers are only trusted if the layout is the one the history
    was written against; otherwise there is nothing sound to list.
    """
    if project.layout_status() == "changed":
        return []
    regions = project.region_map().regions
    names = project.region_names()
    peoples = {p.id: p.name for p in project.all_peoples()}
    touched: Counter[int] = Counter()
    for event in project.events:
        touched.update(event_regions(event))
    rows: list[dict[str, object]] = []
    for region in regions:
        owner = state.owner[region.id] if region.id < len(state.owner) else None
        here = state.places_in(region.id)
        if owner is None and not here and not touched[region.id]:
            continue
        rows.append(
            {
                "region": region.id,
                "name": names[region.id] if region.id < len(names) else f"region {region.id}",
                "terrain": region.dominant_terrain.name.lower(),
                "coastal": region.coastal,
                "holder": peoples.get(owner, owner) if owner is not None else None,
                "places": [
                    {"name": p.name, "kind": p.kind, "standing": p.fell is None} for p in here
                ],
                "events": touched[region.id],
                "ruined": state.is_ruined(region.id, project.config.end_year),
            }
        )
    return sorted(rows, key=lambda r: (str(r["name"]).lower(), int(str(r["region"]))))


def export_markdown(
    project: HistoryWorld,
    deaths: Mapping[str, float] | None = None,
    state: WorldState | None = None,
) -> str:
    """The whole history as Markdown: a chronicle, then one section per people.

    Every line is the current display text (names resolved), so the export matches the UI. Each
    people's section holds its log, then (when it has any) Rulers, Wars, Culture, Faith and Places
    folded from the events like the Details page. ``deaths`` maps people ids to when the replayed
    state says they ceased to exist (a collapse ends a people with no extinction event). With the
    replayed ``state`` the export ends with a gazetteer of the regions; with more than one age the
    chronicle is grouped by age.
    """
    ordered = project.ordered_events()
    texts = dict(zip((e.id for e in ordered), render_events(project, ordered), strict=True))
    names = {p.id: p.name for p in project.all_peoples()}
    trustworthy = project.layout_status() != "changed"
    region_names = project.region_names() if trustworthy else ()
    ages = era_views(project) if ordered else []
    lines = [f"# {_line(project.config.name)}", ""]
    if len(ages) > 1:  # (a history with no great event is one age, which says nothing)
        lines += ["## Ages", ""]
        for age in ages:
            legend = f" — {_line(str(age['legend']))}" if age["legend"] else ""
            span = _span(age["start"], age["end"])
            title = _line(str(age["name"]))
            lines.append(f"- **{title[:1].upper()}{title[1:]}** ({span}){legend}")
        lines.append("")
    lines += ["## Chronicle", ""]
    if len(ages) > 1:
        for number, age in enumerate(ages):
            begin, finish = float(str(age["start"])), float(str(age["end"]))
            last = number == len(ages) - 1
            title = _line(str(age["name"]))
            lines += [f"### {title[:1].upper()}{title[1:]}", ""]
            inside = [e for e in ordered if begin <= e.time < finish or (last and e.time >= begin)]
            lines += [f"- **{format_year(e.time)}** — {_line(texts[e.id])}" for e in inside] or [
                "_Quiet._"
            ]
            lines.append("")
    else:
        lines += [f"- **{format_year(e.time)}** — {_line(texts[e.id])}" for e in ordered] or [
            "_No history yet._"
        ]
    for people in project.all_peoples():
        lines += ["", f"## {_line(people.name)}", ""]
        log = people_log(ordered, people.id)
        lines += [f"- **{format_year(e.time)}** — {_line(texts[e.id])}" for e in log] or [
            "_Nothing recorded._"
        ]
        lines += [
            _line(x) if x else x
            for x in _people_sections(
                ordered, people.id, names, region_names, (deaths or {}).get(people.id), deaths or {}
            )
        ]
    if state is not None:
        places = gazetteer(project, state)
        if places:
            lines += ["", "## Gazetteer", ""]
            for row in places:
                bits = [str(row["terrain"]) + (", coastal" if row["coastal"] else "")]
                bits.append(
                    f"held by {_line(str(row['holder']))}" if row["holder"] else "unclaimed"
                )
                if row["ruined"]:
                    bits.append("in ruins")
                standing = cast("list[dict[str, object]]", row["places"])
                if standing:
                    bits.append(
                        "places: "
                        + ", ".join(
                            _line(str(p["name"])) + ("" if p["standing"] else " (ruin)")
                            for p in standing
                        )
                    )
                bits.append(f"{row['events']} event{'' if row['events'] == 1 else 's'}")
                lines.append(f"- **{_line(str(row['name']))}** — " + "; ".join(bits))
    return "\n".join(lines) + "\n"


_BOLD = re.compile(r"\*\*(.+?)\*\*")
_ITALIC = re.compile(r"(?<![\w_])_(.+?)_(?![\w_])")

_PRINT_STYLE = """
body { font: 11pt/1.45 Georgia, serif; max-width: 42rem; margin: 2rem auto; padding: 0 1rem;
  color: #111; }
h1 { font-size: 2rem; border-bottom: 2px solid #111; padding-bottom: .3rem; }
h2 { font-size: 1.4rem; margin-top: 2rem; break-after: avoid; }
h3 { font-size: 1.1rem; margin-top: 1.2rem; break-after: avoid; }
ul { padding-left: 1.2rem; }
li { margin: .15rem 0; }
@media print {
  body { margin: 0; max-width: none; }
  h2 { break-before: page; }
  h2:first-of-type { break-before: auto; }
  li { break-inside: avoid; }
}
"""


def _inline(text: str) -> str:
    """One line of our own Markdown as HTML: everything escaped first, then bold and italics."""
    escaped = html.escape(text, quote=True)
    return _ITALIC.sub(r"<em>\1</em>", _BOLD.sub(r"<strong>\1</strong>", escaped))


def markdown_to_html(markdown: str, title: str) -> str:
    """A print-ready page from the export's Markdown (only the few forms the export writes).

    Headings, bullet lists, bold, italics and paragraphs; any HTML in the text is escaped, so a
    people or place name can never inject markup.
    """
    body: list[str] = []
    in_list = False
    for raw in markdown.splitlines():
        line = raw.rstrip()
        if line.startswith("- "):
            if not in_list:
                body.append("<ul>")
                in_list = True
            body.append(f"<li>{_inline(line[2:])}</li>")
            continue
        if in_list:
            body.append("</ul>")
            in_list = False
        for marks, tag in (("### ", "h3"), ("## ", "h2"), ("# ", "h1")):
            if line.startswith(marks):
                body.append(f"<{tag}>{_inline(line[len(marks) :])}</{tag}>")
                break
        else:
            if line:
                body.append(f"<p>{_inline(line)}</p>")
    if in_list:
        body.append("</ul>")
    return (
        '<!doctype html><html lang="en"><head><meta charset="utf-8">'
        '<meta name="viewport" content="width=device-width, initial-scale=1">'
        f"<title>{html.escape(title)}</title><style>{_PRINT_STYLE}</style></head>"
        f"<body>{''.join(body)}</body></html>"
    )
