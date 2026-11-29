import uuid
from datetime import datetime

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
        description="Set on caregiver copies (caregiver_missed, possible_double_dose): whose dose it is."
    )

    @computed_field(description="The sentence to show, in English. Caregiver copies say 'Your patient'.")
    @property
    def message(self) -> str:
        return describe(self.type, self.medicine_name, self.slot_number, self.patient_id)


class UnreadCountOut(BaseModel):
    unread: int


class MarkAllReadOut(BaseModel):
    marked: int
