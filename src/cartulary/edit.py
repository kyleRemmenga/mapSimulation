"""Editing a world's history.

A history is a list of events, and the world state is whatever those events add up to, so
changing one event can change everything after it. There are two ways to make an edit, chosen
per edit with ``mode``:

``"record"``
    Rewrite the record only. Nothing is regenerated. The edit is allowed only if the whole
    history still adds up afterwards (every later event still makes sense); otherwise it is
    refused with the first thing that breaks. Use it for text, pinning, and small corrections.

``"resimulate"``
    Make the edit canon and let the future follow from it. Everything *before* the edit is kept
    exactly. Simulated events *after* it are discarded and generated afresh from the state at
    that moment. Events the DM pinned (or wrote) after the edit are kept as fixed facts and
    re-applied at their own times. If one of them can no longer happen, because earlier
    changes made it impossible, it is **not** applied and **not** dropped: a visible warning
    note takes its place (and is also returned in ``EditResult.warnings``), carrying the
    original event, which is retried automatically on the next re-simulation.

Any event the DM edits or adds is *pinned* and marked as the DM's (``source="dm"``), unless the
edit says otherwise (``{"pinned": False}``). Pinned events are what later re-simulations treat as
canon; an unpinned event, even one the DM wrote, is regenerated like any simulated one. A text-only
or pin-only edit defaults to ``mode="record"`` (it changes no fact, so nothing needs regenerating);
anything else defaults to ``"resimulate"``. Pinning a war between peoples that trade or are allied
closes the route / breaks the treaty first, as the engine does, so the pin is not warned away.
A skipped pinned event lives on inside its warning note: edit or delete the note.
Deleting an event removes it and regenerates what follows, but cannot forbid something
similar from happening again; pin an alternative event if you need a specific outcome.

Everything is deterministic: the same project and edit always give the same result.
"""

import json
import math
import random
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, fields, replace
from typing import Any, Literal, Protocol, Self, cast

from pydantic import TypeAdapter, ValidationError

from cartulary.lore import MAX_NAME
from cartulary.model import Event, EventKind, People, children_of, people_payload
from cartulary.project import EventNotFoundError, ProjectError
from cartulary.sim.engine import _Engine  # pyright: ignore[reportPrivateUsage]
from cartulary.sim.state import InvalidEventError, SimContext, WorldState, replay

Mode = Literal["record", "resimulate"]

EDITABLE_FIELDS = frozenset({"text", "time", "kind", "actors", "region", "payload", "pinned"})
MAX_YEAR = 1e12
_WARNING_KEY = "skipped_pinned_event"
_EVENT = TypeAdapter(Event)


class EditConflictError(ProjectError):
    """The edit cannot be made: it contradicts the history around it."""


@dataclass(frozen=True)
class EditWarning:
    """A pinned event that could not happen after an edit (kept inside a note in the log)."""

    event_id: str
    kind: EventKind
    time: float
    reason: str
    note_id: str


class EditableWorld(Protocol):
    """What editing needs of a world: a flat ``Project`` and a planet both provide it.

    The edit functions are generic over it and give back the same kind of world, edited.
    """

    @property
    def events(self) -> tuple[Event, ...]: ...

    @property
    def start_year(self) -> float: ...

    @property
    def end_year(self) -> float: ...

    @property
    def seed(self) -> int: ...

    def ordered_events(self) -> tuple[Event, ...]: ...

    def all_peoples(self) -> tuple[People, ...]: ...

    def edit_context(self) -> SimContext:
        """Replay and re-simulation inputs (raises ``ProjectError`` if the history cannot be
        edited, for example because the map layout changed)."""
        ...

    def with_events(self, events: Sequence[Event]) -> Self:
        """The same world with a new history (checked; raises ``ProjectError`` if invalid)."""
        ...


@dataclass(frozen=True)
class EditResult[W: EditableWorld]:
    """The edited world (``project`` is a ``Project`` or a planet) and any skipped-pin warnings."""

    project: W
    warnings: tuple[EditWarning, ...] = ()


# ---- public operations ------------------------------------------------------------------------


_LORE_KINDS = frozenset({EventKind.SUCCESSION, EventKind.CULTURE, EventKind.FAITH, EventKind.PLACE})


def edit_event[W: EditableWorld](
    project: W,
    event_id: str,
    patch: Mapping[str, object],
    *,
    mode: Mode | None = None,
) -> EditResult[W]:
    """Change fields of an existing event (see ``EDITABLE_FIELDS``) and pin it as the DM's.

    ``kind`` may be given as text and ``actors`` as a list. Without ``mode``, an edit that only
    touches ``text`` and/or ``pinned`` is a record edit; anything else re-simulates.
    """
    old = _find(project, event_id)
    unknown = set(patch) - EDITABLE_FIELDS
    if unknown:
        msg = f"cannot edit {sorted(unknown)}; editable fields: {sorted(EDITABLE_FIELDS)}"
        raise ProjectError(msg)
    chosen: Mode = mode or ("record" if set(patch) <= {"text", "pinned"} else "resimulate")
    values: dict[str, object] = {f.name: getattr(old, f.name) for f in fields(old)}
    values.update(patch)
    values["pinned"] = patch.get(
        "pinned", True
    )  # an edit makes the event canon, unless told not to
    values["source"] = "dm"
    try:
        if isinstance(values["kind"], str):
            values["kind"] = EventKind(values["kind"])
        raw_actors = values["actors"]
        if isinstance(raw_actors, list | tuple):
            values["actors"] = tuple(raw_actors)  # pyright: ignore[reportUnknownArgumentType]
        new = Event(**values)  # type: ignore[arg-type]  # validated by the Event constructor
    except (ValidationError, ValueError) as exc:
        detail = _short(exc) if isinstance(exc, ValidationError) else str(exc)
        raise ProjectError(f"invalid edit: {detail}") from exc
    return _change(project, remove=old, add=new, mode=chosen)


def edit_born_people[W: EditableWorld](project: W, updated: People) -> EditResult[W]:
    """Replace a people born by a split with ``updated`` (same id) inside its birth event.

    The child lives only in its event's payload, so this is a record edit of that event, which
    is pinned as the DM's like any other edit (a re-simulation would otherwise regenerate the
    child and lose the change). Refused unless the whole history still replays.
    """
    for event in sorted(project.events, key=lambda e: e.time):
        if updated.id not in (c.id for c in children_of(event)):
            continue
        payload: dict[str, Any] = json.loads(json.dumps(event.payload))  # (a deep copy)
        stored = people_payload(updated)
        if event.kind == EventKind.SPLIT:
            payload["child"] = stored
        else:
            entry: dict[str, Any]
            for entry in payload["children"]:
                child = cast("dict[str, Any]", entry.get("child") or {})
                if child.get("id") == updated.id:
                    entry["child"] = stored
        return edit_event(project, event.id, {"payload": payload}, mode="record")
    msg = f"unknown people {updated.id!r}"
    raise ProjectError(msg)


RENAMEABLE = ("war", "faith", "culture", "place")  # what rename_lore can rename


def rename_lore[W: EditableWorld](project: W, kind: str, ident: str, name: str) -> EditResult[W]:
    """Give a war, faith, culture or place a new name everywhere the record uses it.

    ``ident`` is the thing's id (a war is known by its current name). The name is rewritten in
    the payloads that define or repeat it and in the text of every event that mentions it, as a
    record edit that changes no fact. Faiths, cultures and places are lore events, so the events
    that define them are pinned (a re-simulation keeps the name); a war's events carry decisions,
    so they are not, and a re-simulation from before the war draws it a fresh name.
    """
    if kind not in RENAMEABLE:
        msg = f"only these can be renamed: {list(RENAMEABLE)}"
        raise ProjectError(msg)
    new = " ".join(name.split())
    if not new or len(new) > MAX_NAME or any(c in new for c in "{}") or not new.isprintable():
        msg = f"a name must be 1 to {MAX_NAME} printable characters without braces"
        raise ProjectError(msg)
    key = {"faith": "faith", "culture": "culture", "place": "place"}.get(kind)

    def named(payload: Mapping[str, Any]) -> dict[str, Any] | None:
        """The nested {id, name} dict this payload holds for the thing, if any."""
        found = payload.get(key) if key else None
        if isinstance(found, dict):
            entry = cast("dict[str, Any]", found)
            if entry.get("id") == ident:
                return entry
        return None

    old: str | None = ident if kind == "war" else None
    taken: set[str] = set()
    for event in project.events:
        if kind == "war":
            current = event.payload.get("war_name")
            if isinstance(current, str):
                taken.add(current)
            continue
        for k in ("faith", "culture", "place"):
            if k != key:
                continue
            nested = event.payload.get(k)
            if isinstance(nested, dict):
                entry = cast("dict[str, Any]", nested)
                label = entry.get("name")
                if isinstance(label, str):
                    taken.add(label)
                    if entry.get("id") == ident and old is None:
                        old = label
    if old is None or (kind == "war" and ident not in taken):
        msg = f"there is no such {kind} in this history"
        raise ProjectError(msg)
    if new == old:
        return EditResult(project, ())
    if new in taken:
        msg = f"another {kind} already has that name"
        raise ProjectError(msg)

    # only whole names are replaced (not the same letters inside a longer word or name)
    whole = re.compile(rf"(?<!\w){re.escape(old)}(?!\w)")
    events: list[Event] = []
    for event in project.ordered_events():
        payload: dict[str, Any] = json.loads(json.dumps(event.payload))
        changed = False
        if kind == "war":
            if payload.get("war_name") == old:
                payload["war_name"] = new
                changed = True
        else:
            nested = named(payload)
            if nested is not None:
                nested["name"] = new
                changed = True
        text = whole.sub(lambda _: new, event.text)
        if not changed and text == event.text:
            events.append(event)
            continue
        pinned = event.pinned or (changed and event.kind in _LORE_KINDS)
        events.append(
            replace(
                event,
                payload=payload,
                text=text,
                pinned=pinned,
                source="dm" if pinned and not event.pinned else event.source,
            )
        )
    ctx = project.edit_context()
    _replay_or_conflict(ctx, events, project.start_year, "that rename broke the history")
    return EditResult(project.with_events(events), ())


def delete_event[W: EditableWorld](
    project: W, event_id: str, *, mode: Mode = "resimulate"
) -> EditResult[W]:
    """Remove an event (and, in ``"resimulate"`` mode, regenerate what followed it)."""
    return _change(project, remove=_find(project, event_id), add=None, mode=mode)


def insert_event[W: EditableWorld](
    project: W, event: Event, *, mode: Mode = "resimulate"
) -> EditResult[W]:
    """Add a new event as the DM's pinned fact. Its id must be unused (see ``new_event_id``)."""
    if event.id in all_ids(project):
        msg = f"an event with id {event.id!r} already exists (or was skipped into a warning)"
        raise ProjectError(msg)
    pinned = replace(event, pinned=True, source="dm")
    return _change(project, remove=None, add=pinned, mode=mode)


def reroll[W: EditableWorld](project: W, from_time: float, *, variant: int = 0) -> EditResult[W]:
    """Regenerate all unpinned simulated history from ``from_time`` on (``variant`` re-rolls)."""
    return _change(
        project, remove=None, add=None, mode="resimulate", cut=from_time, variant=variant
    )


def new_event_id(project: EditableWorld, prefix: str = "dm") -> str:
    """An unused event id such as ``dm000001``; ids are never reused below the highest in use."""
    used = all_ids(project)
    pattern = re.compile(re.escape(prefix) + r"(\d{6,})")
    highest = 0
    for event_id in used:
        match = pattern.fullmatch(event_id)
        if match:
            highest = max(highest, int(match.group(1)))
    n = highest + 1
    while f"{prefix}{n:06d}" in used:
        n += 1
    return f"{prefix}{n:06d}"


def all_ids(project: EditableWorld) -> set[str]:
    """Every event id in use: live events plus originals preserved inside warning notes."""
    used = {e.id for e in project.events}
    for event in project.events:
        original = event.payload.get("skipped_event")
        if event.payload.get("warning") == _WARNING_KEY and isinstance(original, dict):
            skipped = original.get("id")
            if isinstance(skipped, str):
                used.add(skipped)
    return used


def carried_facts(events: Sequence[Event]) -> list[Event]:
    """The DM's facts in a history, oldest first: the pinned events, and the originals of pinned
    events that were skipped into warnings (so a fresh run can try them again). Foundings are the
    world's setup, not facts to carry."""
    facts: list[Event] = []
    for event in sorted(events, key=lambda e: e.time):
        original = _revived(event)
        if original is not None:
            facts.append(original)
        elif event.pinned and event.kind != EventKind.FOUNDING:
            facts.append(event)
    return facts


def warnings_in(project: EditableWorld) -> tuple[EditWarning, ...]:
    """Every skipped-pinned-event warning currently recorded in the history."""
    return _warnings(project.events)


# ---- machinery ----------------------------------------------------------------------------------


def _find(project: EditableWorld, event_id: str) -> Event:
    for event in project.events:
        if event.id == event_id:
            return event
    msg = f"no event with id {event_id!r}"
    raise EventNotFoundError(msg)


def _short(exc: ValidationError) -> str:
    errors = exc.errors(include_input=False, include_url=False, include_context=False)
    return "; ".join(f"{'.'.join(str(p) for p in e['loc'])}: {e['msg']}" for e in errors[:3])


def _replay_or_conflict(
    ctx: SimContext, events: list[Event], start: float, what: str
) -> WorldState:
    try:
        return replay(ctx, events, start)
    except InvalidEventError as exc:
        msg = f"{what}: {exc}"
        raise EditConflictError(msg) from exc


def _insert(events: list[Event], event: Event, at: int | None) -> list[Event]:
    """Insert keeping chronological order: at ``at`` if that keeps it, else after equal times."""
    out = list(events)
    if (
        at is not None
        and (at == 0 or out[at - 1].time <= event.time)
        and (at >= len(out) or event.time <= out[at].time)
    ):
        out.insert(at, event)
        return out
    position = len(out)
    for i, other in enumerate(out):
        if other.time > event.time:
            position = i
            break
    out.insert(position, event)
    return out


def _change[W: EditableWorld](
    project: W,
    *,
    remove: Event | None,
    add: Event | None,
    mode: Mode,
    cut: float | None = None,
    variant: int = 0,
) -> EditResult[W]:
    ctx = project.edit_context()
    if cut is not None and not (math.isfinite(cut) and abs(cut) <= MAX_YEAR):
        msg = "the time to re-roll from must be a finite year"
        raise ProjectError(msg)
    if add is not None and not project.start_year <= add.time <= project.end_year:
        msg = (
            f"an event at {add.time:g} falls outside the simulated period "
            f"({project.start_year:g} to {project.end_year:g})"
        )
        raise EditConflictError(msg)
    if add is not None:
        # (peoples the history gives birth to count, including the ones this very event creates)
        born = {p.id for p in (*project.all_peoples(), *children_of(add))}
        unknown = [a for a in add.actors if a not in ctx.peoples and a not in born]
        if unknown:
            msg = f"unknown peoples: {', '.join(unknown)}"
            raise ProjectError(msg)
    ordered = list(project.ordered_events())
    index = next((i for i, e in enumerate(ordered) if remove and e.id == remove.id), None)
    rest = [e for e in ordered if not (remove and e.id == remove.id)]
    start = project.start_year

    if mode == "record":
        events = _insert(rest, add, index) if add else rest
        _replay_or_conflict(
            ctx,
            events,
            start,
            "that change would break the history after it; use mode='resimulate' to regenerate it",
        )
        return EditResult(project.with_events(events), ())

    # Where the history is cut: everything before this position is kept exactly, including events
    # at the same instant that precede the edited one (a war's end just before an extinction).
    if cut is not None:
        from_time = max(cut, project.start_year)  # "before the world began" means "from the start"
        cut_index = next((i for i, e in enumerate(rest) if e.time >= from_time), len(rest))
    else:
        positions: list[int] = []
        times: list[float] = []
        if remove is not None and index is not None:
            positions.append(index)
            times.append(remove.time)
        if add is not None:
            positions.append(sum(1 for e in rest if e.time <= add.time))  # after equal times
            times.append(add.time)
        cut_index = min(positions)
        from_time = min(times)
    past = rest[:cut_index]
    future = rest[cut_index:]
    forced = _forced_events(future, add, from_time)
    state = _replay_or_conflict(ctx, past, start, "the history before the edit is inconsistent")

    anchor = add or remove
    # Lore must not steer the dice: the key counts only events that are not lore, and an anchor
    # that is lore gets a shared token, so adding or removing a ruler, culture or faith re-rolls
    # nothing by itself. (Culture and faith events still change what follows through the odds
    # they modify, `kinship` and `bond`, and a different history gets different fate-stream draws.)
    lore_anchor = anchor is not None and anchor.kind in _LORE_KINDS
    key = f"{project.seed}:resim:{'lore' if lore_anchor else anchor.id if anchor else 'all'}"
    key += f":{sum(e.kind not in _LORE_KINDS for e in project.events)}:{from_time!r}:{variant}"
    engine = _Engine(
        ctx,
        random.Random(key),
        from_time,
        project.end_year,
        random.Random(key + ":disasters"),
        lore_rng=random.Random(key + ":lore"),
        fate_rng=random.Random(key + ":fate"),
    )
    reserved = all_ids(project) | {e.id for e in forced}
    result = engine.resume(
        state, from_time=from_time, reserved_ids=reserved, forced=forced, past=past
    )
    events = [*past, *result.events]
    if add is not None:
        for warning in _warnings(result.events):
            if warning.event_id == add.id:
                msg = f"that edit cannot happen: {warning.reason}"
                raise EditConflictError(msg)
    return EditResult(project.with_events(events), _warnings(result.events))


def _forced_events(future: list[Event], add: Event | None, from_time: float) -> list[Event]:
    """Pinned facts to keep after the cut, with skipped pinned events revived to retry."""
    forced: list[tuple[float, int, int, Event]] = []
    for i, event in enumerate(future):
        original = _revived(event)
        if original is not None and original.time >= from_time:
            forced.append((original.time, 1, i, original))  # a warning note: retry what it replaced
        elif original is not None or event.pinned or event.kind == EventKind.FOUNDING:
            # (foundings are the world's setup, not simulated chance: never regenerated; a warning
            # whose original lies before the cut cannot be retried there and stays as a note)
            forced.append((event.time, 1, i, event))
    if add is not None:
        forced.append((add.time, 0, -1, add))  # the edit itself wins ties on time
    forced.sort(key=lambda item: item[:3])
    return [item[3] for item in forced]


def _revived(event: Event) -> Event | None:
    if event.kind != EventKind.NOTE or event.payload.get("warning") != _WARNING_KEY:
        return None
    if event.pinned:
        return None  # a warning the DM adopted as their own note stays a note
    try:  # the stored copy is plain JSON, so read it back as JSON (lists, string kinds)
        return _EVENT.validate_json(json.dumps(event.payload.get("skipped_event")))
    except (ValidationError, ValueError):
        return None


def _warnings(events: tuple[Event, ...] | list[Event]) -> tuple[EditWarning, ...]:
    found: list[EditWarning] = []
    for event in events:
        if event.kind != EventKind.NOTE or event.payload.get("warning") != _WARNING_KEY:
            continue
        original = event.payload.get("skipped_event")
        if not isinstance(original, dict):
            continue
        reason = event.payload.get("reason")
        try:  # a hand-edited note may be garbage: report only what can be read
            found.append(
                EditWarning(
                    event_id=str(original["id"]),
                    kind=EventKind(str(original["kind"])),
                    time=float(original["time"]),  # type: ignore[arg-type]
                    reason=reason if isinstance(reason, str) else "",
                    note_id=event.id,
                )
            )
        except (KeyError, ValueError, TypeError):
            continue
    return tuple(found)
