import uuid
from datetime import datetime, time

from pydantic import BaseModel, ConfigDict, Field, model_validator

from app.schemas.common import FullName, PhoneNumber, Timezone


class UserOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    email: str
    full_name: str
    timezone: str
    role: int
    phone_number: str | None
    created_at: datetime
    photo_consent_at: datetime | None = Field(
        None, description="When the patient allowed the bottle's camera; null means no photos are taken."
    )


class UserUpdate(BaseModel):
    full_name: FullName | None = None
    timezone: Timezone | None = None
    phone_number: PhoneNumber | None = None
    photo_consent: bool | None = Field(
        None,
        description="true allows the bottle's camera to photograph the drawer (health data, Law 151/2020). "
        "false withdraws consent and deletes every stored photo of this account.",
    )


class SettingsOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    snooze_min: int
    missed_after_min: int
    low_supply_pills: int
    buzzer: bool
    led_color: str
    quiet_hours_start: time | None
    quiet_hours_end: time | None


class SettingsUpdate(BaseModel):
    """Every field is optional: only the fields sent are changed."""

    snooze_min: int | None = Field(None, ge=1, le=60)
    missed_after_min: int | None = Field(None, ge=30, le=240)
    low_supply_pills: int | None = Field(None, ge=0, le=100)
    buzzer: bool | None = None
    led_color: str | None = Field(None, pattern=r"^[a-z]{3,20}$")
    quiet_hours_start: time | None = None
    quiet_hours_end: time | None = None

    @model_validator(mode="after")
    def quiet_hours_come_in_pairs(self) -> "SettingsUpdate":
        sent = self.model_fields_set
        if ("quiet_hours_start" in sent) != ("quiet_hours_end" in sent):
            raise ValueError("Send quiet_hours_start and quiet_hours_end together.")
        if (self.quiet_hours_start is None) != (self.quiet_hours_end is None):
            raise ValueError("Set both quiet hours, or clear both with null.")
        return self
