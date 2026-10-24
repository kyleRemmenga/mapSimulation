"""Request bodies and views shared by the flat-project and planet routes (editing and the hand)."""

from typing import Annotated, Any

from pydantic import BaseModel, Field

from cartulary.edit import EditWarning, Mode


class EditBody(BaseModel):
    patch: dict[str, Any]
    mode: Mode | None = None


class HandBody(BaseModel):
    """An order from the DM's hand (see ``hand.order_event``)."""

    order: Annotated[str, Field(max_length=40)]
    time: Annotated[float, Field(ge=-1e12, le=1e12, allow_inf_nan=False)]
    actors: Annotated[list[Annotated[str, Field(max_length=80)]], Field(max_length=2)] = []
    region: Annotated[int, Field(ge=0, le=10**6)] | None = None
    disaster: Annotated[str, Field(max_length=40)] = "earthquake"
    severity: Annotated[float, Field(ge=0.0, le=1.0, allow_inf_nan=False)] = 0.5
    gift: Annotated[str, Field(max_length=20)] | None = None  # crown_figure: a lore.GIFTS gift
    name: Annotated[str, Field(max_length=120)] | None = None  # crown_figure: the figure's name


class RerollBody(BaseModel):
    from_time: Annotated[float, Field(ge=-1e12, le=1e12, allow_inf_nan=False)]
    variant: Annotated[int, Field(ge=-(10**9), le=10**9)] = 0


class CompareBody(BaseModel):
    variant: Annotated[int, Field(ge=-(10**9), le=10**9)]


class VariantBody(BaseModel):
    """A future re-rolled from ``from_time`` (``variant``), viewed at ``time`` (default end)."""

    from_time: Annotated[float, Field(ge=-1e12, le=1e12, allow_inf_nan=False)]
    variant: Annotated[int, Field(ge=-(10**9), le=10**9)]
    time: Annotated[float, Field(ge=-1e12, le=1e12, allow_inf_nan=False)] | None = None


def warning_view(w: EditWarning) -> dict[str, Any]:
    """A skipped pinned event, as the clients show it."""
    return {
        "event_id": w.event_id,
        "kind": w.kind.value,
        "time": w.time,
        "reason": w.reason,
        "note_id": w.note_id,
    }
