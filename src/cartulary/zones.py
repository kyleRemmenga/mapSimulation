"""Dead zones: the DM paints land that is hard (or impossible) to live on, from a chosen year.

A zone is a ``zone`` event (see ``sim/state.py``): from its time the listed regions carry a
``dead`` scar, so they support fewer people (capacity x (1 - strength)), cannot be settled at
strength 0.9 or more, and harden every border into them (a painted band can cut a realm in two,
which ``isolation_effect`` turns into a secession). Terrain, regions and the layout never change.

This module is the pure glue between a painted set of cells and that event: ``regions_under``
maps cells to regions (the same ``labels`` grid on a flat map and a planet), and ``zone_event``
builds and checks the event for ``edit.insert_event``. Coordinates: a flat map's cell is
``(x, y)`` with the origin at the top-left, x to the right, y down; a planet's cell is an index
into its sphere. Both are turned into flat indices into ``labels.ravel()`` before they get here.
"""

import math
import unicodedata
from collections.abc import Sequence

import numpy as np
from numpy.typing import NDArray
from pydantic import JsonValue

from cartulary.edit import EditableWorld
from cartulary.lore import MAX_NAME
from cartulary.model import Event, EventKind
from cartulary.project import ProjectError
from cartulary.sim.state import MAX_ZONE_REGIONS, InvalidEventError, WorldState, replay

DEFAULT_MIN_COVER = 0.5  # a region joins a painted zone when this share of its cells is painted
MAX_ZONE_CELLS = 200_000  # most cells one request may paint
_LISTED = 3  # regions named in a zone's log line before "and N more"


def flat_indices(cells: Sequence[tuple[int, int]], width: int, height: int) -> list[int]:
    """Flat (row-major) indices of flat-map cells ``(x, y)``; out-of-range cells are refused."""
    if len(cells) > MAX_ZONE_CELLS:
        msg = f"paint at most {MAX_ZONE_CELLS:,} cells at a time"
        raise ProjectError(msg)
    found: list[int] = []
    for x, y in cells:
        if not (0 <= x < width and 0 <= y < height):
            msg = "painted cells must lie on the map"
            raise ProjectError(msg)
        found.append(y * width + x)
    return found


def regions_under(
    labels: NDArray[np.int32], painted: Sequence[int], min_cover: float = DEFAULT_MIN_COVER
) -> list[int]:
    """Region ids where at least ``min_cover`` of the region's cells are among ``painted``.

    ``painted`` holds flat indices into ``labels.ravel()`` (duplicates count once). Water (-1)
    never counts. A region needs at least one painted cell, whatever ``min_cover`` is.
    """
    if not math.isfinite(min_cover) or not 0.0 <= min_cover <= 1.0:
        msg = "min_cover must be between 0 and 1"
        raise ProjectError(msg)
    flat = labels.ravel()
    unique = np.unique(np.asarray(painted, dtype=np.int64))
    if unique.size and (unique[0] < 0 or unique[-1] >= flat.size):
        msg = "painted cells must lie on the map"
        raise ProjectError(msg)
    hit = flat[unique]
    hit = hit[hit >= 0]
    if hit.size == 0:
        return []
    size = int(flat.max()) + 1
    totals = np.bincount(flat[flat >= 0], minlength=size)
    painted_counts = np.bincount(hit, minlength=size)
    chosen = (painted_counts > 0) & (painted_counts >= min_cover * totals)
    return [int(r) for r in np.flatnonzero(chosen)]


def zone_event(
    world: EditableWorld,
    event_id: str,
    action: str,
    time: float,
    regions: Sequence[int],
    *,
    strength: float = 1.0,
    until: float | None = None,
    label: str | None = None,
) -> Event:
    """The unpinned ``zone`` event for ``action`` ("paint" or "clear") over ``regions`` at ``time``.

    It is checked against the world as it stood at ``time`` (regions exist; for a clear, a dead
    zone stands there), so a bad request is a ``ProjectError`` rather than a skipped pin. Uses no
    randomness; the caller inserts it with ``edit.insert_event(mode="resimulate")``.
    """
    if action not in ("paint", "clear"):
        msg = "action must be paint or clear"
        raise ProjectError(msg)
    if not math.isfinite(time):
        msg = "time must be a finite number"
        raise ProjectError(msg)
    chosen = sorted(set(regions))
    if not chosen:
        msg = "no region lies under the painted cells"
        raise ProjectError(msg)
    if len(chosen) > MAX_ZONE_REGIONS:
        msg = f"a zone may cover at most {MAX_ZONE_REGIONS} regions"
        raise ProjectError(msg)
    count = len(world.edit_context().regions.regions)
    if chosen[0] < 0 or chosen[-1] >= count:
        msg = "regions must exist on the map"
        raise ProjectError(msg)
    name = _clean_label(label)
    payload: dict[str, JsonValue] = {"action": action, "regions": list(chosen)}
    if action == "paint":
        if not math.isfinite(strength) or not 0.0 < strength <= 1.0:
            msg = "strength must be above 0 and at most 1"
            raise ProjectError(msg)
        if until is not None and (not math.isfinite(until) or until <= time):
            msg = "a zone must end after it starts"
            raise ProjectError(msg)
        payload["strength"] = strength
        payload["until"] = until
        if name:
            payload["label"] = name
    event = Event(
        id=event_id,
        time=time,
        kind=EventKind.ZONE,
        region=chosen[0],
        text=zone_text(action, chosen, name, until),
        payload=payload,
    )
    ctx = world.edit_context()
    events = [e for e in world.ordered_events() if e.time <= time]
    try:
        state: WorldState = replay(ctx, events, world.start_year)
        state.apply(event)
    except InvalidEventError as exc:
        msg = f"that zone cannot be laid then: {exc}"
        raise ProjectError(msg) from exc
    return event


def _clean_label(label: str | None) -> str | None:
    """The label as it goes into the log: trimmed, no placeholder braces, not huge."""
    if label is None:
        return None
    spaced = " ".join(label.split())
    kept = "".join(
        c for c in spaced if c not in "{}" and unicodedata.category(c) not in ("Cc", "Cf")
    )
    text = " ".join(kept.split())[:MAX_NAME]
    return text or None


def zone_text(action: str, regions: Sequence[int], label: str | None, until: float | None) -> str:
    """The log line of a zone event (region references render as names)."""
    shown = ", ".join("{region:" + str(r) + "}" for r in regions[:_LISTED])
    if len(regions) > _LISTED:
        shown += f" and {len(regions) - _LISTED} more"
    if action == "clear":
        return f"The dead zone over {shown} is lifted."
    text = f"The {label} ({shown}) are" if label else f"{shown} are"
    text += " declared a dead zone"
    return text + ("." if until is None else f", until the year {until:g}.")
