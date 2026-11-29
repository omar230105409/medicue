"""Messages between the smart bottle (ESP32) and the backend."""

import uuid
from datetime import datetime, time

from pydantic import AwareDatetime, BaseModel, Field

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


class DeviceScheduleOut(BaseModel):
    server_time: datetime = Field(description="Set the bottle's clock from this if NTP is unavailable.")
    settings: DeviceSettingsOut
    doses: list[DeviceDoseOut] = Field(description="Pending doses for the next 24 hours, oldest first.")
    pairing_code_needed: bool = Field(
        False,
        description="Unpaired and no valid code (never set, or cancelled after 5 wrong tries): "
        "generate a new 6-digit code, show it on the OLED and POST it to /device-api/pairing-code.",
    )


class DeviceEventIn(BaseModel):
    slot_number: int | None = Field(None, ge=1, le=32)
    type: DeviceEventType
    occurred_at: AwareDatetime = Field(description="Real time on the bottle, with timezone (UTC 'Z').")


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
    pairing_code: str = Field(pattern=r"^[0-9]{6}$", description="The new code shown on the bottle's screen.")
