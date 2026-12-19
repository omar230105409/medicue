"""Bottle photos: the upload answer and the photos the patient can view for a dose."""

import uuid
from datetime import datetime
from typing import Literal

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
    aligned: bool = Field(description="False: the corner markers were not found, so the slots are a guess.")
    markers_found: int
    markers_total: int
    error: str | None
    model_version: str
    slots: list[CameraTestSlot]


class CameraTestOut(BaseModel):
    problem: str | None = Field(description="Why the bottle can't send photos now, or null when it can.")
    photo: CameraTestPhoto | None = Field(description="The bottle's newest photo, or null.")
