import uuid
from datetime import datetime

from pydantic import BaseModel, ConfigDict, EmailStr, Field


class CaregiverAdd(BaseModel):
    email: EmailStr = Field(description="Email of an existing MediCue account (any case).")
    notify_on_missed: bool = True


class CaregiverUpdate(BaseModel):
    notify_on_missed: bool


class CaregiverPersonOut(BaseModel):
    """What a patient sees about a caregiver they added. The caregiver never agreed to share more
    (no phone or timezone) because links are created without their consent in Term 1."""

    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    full_name: str
    email: str


class PersonOut(BaseModel):
    """What a caregiver sees about a patient: the patient chose to add them, so contact details
    and the timezone (needed to read dose times) are shared."""

    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    full_name: str
    email: str
    phone_number: str | None
    timezone: str


class CaregiverOut(BaseModel):
    """A link as the patient sees it: who looks after them."""

    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID = Field(description="Link id, for PATCH/DELETE /caregivers/{link_id}.")
    notify_on_missed: bool
    caregiver: CaregiverPersonOut


class PatientLinkOut(BaseModel):
    """A link as the caregiver sees it: whom they look after."""

    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID = Field(description="Link id, for PATCH/DELETE /caregivers/{link_id}.")
    notify_on_missed: bool
    patient: PersonOut


class InviteOut(BaseModel):
    code: str = Field(description="Give this to the caregiver, e.g. ABCD-EFGH. Shown only now.")
    expires_at: datetime = Field(description="The code works until then (48 hours) and only once.")


class InviteAccept(BaseModel):
    code: str = Field(
        min_length=8, max_length=20, description="The patient's code; dashes and spaces are ignored."
    )
