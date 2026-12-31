import uuid
from datetime import datetime
from typing import Any

from pydantic import BaseModel, ConfigDict, Field, computed_field

from app.constants import NotificationType
from app.services.notification_service import describe


class NotificationOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: str = Field(description="Fixed key, e.g. dose_missed:<dose_id>. Use it in /notifications/{id}/read.")
    user_id: uuid.UUID
    type: NotificationType
    created_at: datetime
    read_at: datetime | None
    medicine_name: str | None
    slot_number: int | None
    scheduled_at: datetime | None
    patient_id: uuid.UUID | None = Field(
        description=(
            "Set on caregiver copies (caregiver_missed, possible_double_dose): whose dose it is. On "
            "caregiver_invite: the patient who sent the invite."
        )
    )
    details: dict[str, Any] | None = Field(
        default=None,
        description=(
            "Extra facts, by type. wrong_slot: {due_medicine_name, due_slot_number} of the dose due in "
            "another slot (absent when nothing is due), e.g. to highlight that slot. "
            "low_supply: {reason: strip_empty | strip_last_pill, pills_seen: 0 | 1} when the camera saw that "
            "the slot needs a new strip (absent on the count-based alert). "
            "caregiver_invite: {patient_name}. caregiver_accepted: {caregiver_name}."
        ),
    )

    @computed_field(description="The sentence to show, in English. Caregiver copies say 'Your patient'.")
    @property
    def message(self) -> str:
        return describe(self.type, self.medicine_name, self.slot_number, self.patient_id, self.details)


class UnreadCountOut(BaseModel):
    unread: int


class MarkAllReadOut(BaseModel):
    marked: int
