"""Bottle photos: the upload answer and the photos the patient can view for a dose."""

import uuid
from datetime import datetime
from typing import Annotated, Literal

from pydantic import BaseModel, Field

from app.constants import StripSide

CAPTURE_ID_PATTERN = r"^[A-Za-z0-9_-]{8,64}$"


class SnapshotAccepted(BaseModel):
    snapshot_id: uuid.UUID
    status: Literal["queued"] = Field(description="The photo is stored and waits for the vision worker.")


class SnapshotDuplicate(BaseModel):
    """409 DUPLICATE_SNAPSHOT: this capture_id was already received. Stop retrying it."""

    detail: str
    code: Literal["DUPLICATE_SNAPSHOT"]
    snapshot_id: uuid.UUID


class PhotoReadingOut(BaseModel):
    slot_number: int
    pills_left: int | None = Field(description="None when the slot could not be read.")
    pockets_used: int | None
    strip_side: StripSide
    confidence: float


class DosePhotoOut(BaseModel):
    snapshot_id: uuid.UUID
    captured_at: datetime
    url: str = Field(description="Open this to download the JPEG. It stops working at expires_at.")
    expires_at: datetime
    readings: list[PhotoReadingOut] = Field(description="What the camera saw in each slot of this photo.")


Fraction = Annotated[float, Field(ge=0, le=1, allow_inf_nan=False)]
PhotoPoint = tuple[Fraction, Fraction]  # x, y as fractions of the photo's width and height

# 4 corners (top-left, top-right, bottom-right, bottom-left) as fractions of the photo's width and height.
Outline = list[tuple[float, float]]


class CameraTestPill(BaseModel):
    full: bool = Field(description="True: a pill is still in the pocket. False: the pocket is empty.")
    score: float
    outline: Outline


class CameraTestSlot(PhotoReadingOut):
    medicine_name: str | None
    sure: bool = Field(description="The confidence is high enough to trust the count.")
    outline: Outline
    pills: list[CameraTestPill]


class CameraTestPhoto(BaseModel):
    snapshot_id: uuid.UUID
    captured_at: datetime
    url: str
    expires_at: datetime
    width: int = Field(description="Photo size in pixels; 0 when the photo could not be opened.")
    height: int
    aligned: bool = Field(description="False: the slots were not located, so their outlines are a guess.")
    markers_found: int
    markers_total: int = Field(
        description="Corner markers on this kind of drawer. 0: it has none, its slot positions must be set."
    )
    slot_edges: list[tuple[PhotoPoint, PhotoPoint]] | None = Field(
        description="The slot positions set for this bottle (see PUT .../camera/slot-positions), or null."
    )
    error: str | None
    model_version: str
    slots: list[CameraTestSlot]


class CameraTestOut(BaseModel):
    problem: str | None = Field(description="Why the bottle can't send photos now, or null when it can.")
    photo: CameraTestPhoto | None = Field(description="The bottle's newest photo, or null.")


class SlotPositionsIn(BaseModel):
    snapshot_id: uuid.UUID = Field(description="The photo the positions were marked on.")
    edges: list[tuple[PhotoPoint, PhotoPoint]] = Field(
        min_length=2,
        max_length=33,
        description="The walls between the slots, from slot 1 to the last slot: outer wall, dividers, outer "
        "wall. For each wall the top and the bottom end of its rim (its upper edge) in the photo. A drawer "
        "with 4 slots has 5 walls.",
    )


class SlotPositionsOut(BaseModel):
    edges: list[tuple[PhotoPoint, PhotoPoint]] | None = Field(description="Null: not set yet.")
    guard_markers: int = Field(
        description="Markers beside the drawer seen in that photo. With at least 1, the bottle notices when "
        "its camera has moved and asks for new positions instead of miscounting."
    )
