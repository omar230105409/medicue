import uuid
from datetime import datetime

from pydantic import BaseModel, ConfigDict, Field

from app.constants import NotificationType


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
    patient_id: uuid.UUID | None = Field(description="Set on caregiver_missed: whose dose was missed.")


class UnreadCountOut(BaseModel):
    unread: int


class MarkAllReadOut(BaseModel):
    marked: int
