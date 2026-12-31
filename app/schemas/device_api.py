"""Messages between the smart bottle (ESP32) and the backend."""

import uuid
from datetime import datetime, time

from pydantic import AwareDatetime, BaseModel, Field, model_validator

from app.constants import DeviceEventType


class DeviceSettingsOut(BaseModel):
    buzzer: bool
    led_color: str
    snooze_min: int
    max_snoozes: int = Field(description="The bottle stops offering snooze after this many.")
    quiet_hours_start: time | None
    quiet_hours_end: time | None


class DeviceDoseOut(BaseModel):
    dose_id: uuid.UUID
    slot_number: int
    scheduled_at: datetime
    window_end: datetime = Field(description="After this the dose counts as missed; stop reminding.")
    pills: int
    snoozed_until: datetime | None = Field(
        None, description="The patient snoozed this reminder in the app: don't buzz again before this."
    )


class DeviceScheduleOut(BaseModel):
    server_time: datetime = Field(description="Set the bottle's clock from this if NTP is unavailable.")
    settings: DeviceSettingsOut
    doses: list[DeviceDoseOut] = Field(description="Pending doses for the next 24 hours, oldest first.")
    pairing_code_needed: bool = Field(
        False,
        description="Unpaired and no valid code (never set, or cancelled after 5 wrong tries): "
        "generate a new 6-digit code, print it on the serial port and POST it to /device-api/pairing-code.",
    )
    camera_active: bool = Field(
        False,
        description="Take a photo after every drawer close and POST it to /device-api/snapshots. False when "
        "the server's camera mode is off, the camera is switched off for this bottle, or the owner has not "
        "allowed photos.",
    )


class DeviceEventIn(BaseModel):
    slot_number: int | None = Field(
        None,
        ge=1,
        le=32,
        description="Required for slot_opened / slot_closed; must be null for drawer_opened / drawer_closed "
        "(the drawer bottle has one drawer for all slots).",
    )
    type: DeviceEventType
    occurred_at: AwareDatetime = Field(description="Real time on the bottle, with timezone (UTC 'Z').")

    @model_validator(mode="after")
    def _slot_number_fits_type(self) -> "DeviceEventIn":
        if self.type in ("drawer_opened", "drawer_closed") and self.slot_number is not None:
            raise ValueError(f"{self.type} has no slot_number (one drawer holds every slot)")
        if self.type in ("slot_opened", "slot_closed") and self.slot_number is None:
            raise ValueError(f"{self.type} needs a slot_number")
        return self


class DeviceEventsBatch(BaseModel):
    events: list[DeviceEventIn] = Field(min_length=1, max_length=100)


class RejectedEvent(BaseModel):
    index: int
    reason: str


class DeviceEventsResult(BaseModel):
    saved: int
    duplicates: int
    rejected: list[RejectedEvent]
    matched_dose_ids: list[uuid.UUID]


class HeartbeatIn(BaseModel):
    firmware_version: str = Field(pattern=r"^[0-9A-Za-z.\-+]{1,20}$", examples=["1.0.3"])


class PairingCodeIn(BaseModel):
    pairing_code: str = Field(pattern=r"^[0-9]{6}$", description="The new code that belongs to the bottle.")
