import uuid
from datetime import datetime
from typing import Annotated

from pydantic import BaseModel, ConfigDict, Field

DeviceName = Annotated[str, Field(min_length=1, max_length=60)]


class DevicePairRequest(BaseModel):
    serial_number: str = Field(min_length=1, max_length=40, examples=["MC-0001"])
    pairing_code: str = Field(pattern=r"^[0-9]{6}$", examples=["482913"])
    name: DeviceName | None = Field(None, examples=["Dad's bottle"])


class DeviceUpdate(BaseModel):
    name: DeviceName


class DeviceOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    serial_number: str
    name: str
    firmware_version: str
    last_seen_at: datetime | None
    is_online: bool = Field(description="Seen by the server in the last 10 minutes.")


class SlotOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    slot_number: int
    medicine_id: uuid.UUID | None
    medicine_name: str | None
    pills_remaining: int


class SlotAssign(BaseModel):
    medicine_id: uuid.UUID | None = Field(description="The medicine to put in the slot, or null to empty it.")
    pills_remaining: int | None = Field(None, ge=0, le=1000, description="Pills put in the slot (optional).")


class SlotRefill(BaseModel):
    pills_remaining: int = Field(ge=0, le=1000)
