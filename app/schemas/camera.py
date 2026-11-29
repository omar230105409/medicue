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
