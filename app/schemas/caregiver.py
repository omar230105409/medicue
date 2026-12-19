import uuid
from datetime import datetime

from pydantic import BaseModel, ConfigDict, EmailStr, Field

from app.constants import CaregiverLinkStatus


class CaregiverAdd(BaseModel):
    email: EmailStr = Field(description="Email of an existing MediCue account (any case).")
    notify_on_missed: bool = True


class CaregiverUpdate(BaseModel):
    notify_on_missed: bool


class CaregiverPersonOut(BaseModel):
    """What a patient sees about a caregiver they added: name and email only (no phone or timezone),
    also once the caregiver has accepted."""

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
    status: CaregiverLinkStatus = Field(
        description="'pending' until the caregiver accepts (POST /caregivers/{link_id}/accept). A pending "
        "link gives no access to doses and sends no alerts."
    )
    created_at: datetime | None = Field(description="When the invite was sent (null on links before 0012).")
    accepted_at: datetime | None
    caregiver: CaregiverPersonOut


class PatientLinkOut(BaseModel):
    """A link as the caregiver sees it: whom they look after."""

    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID = Field(
        description="Link id, for PATCH/DELETE /caregivers/{link_id} and POST /caregivers/{link_id}/accept."
    )
    notify_on_missed: bool
    status: CaregiverLinkStatus = Field(
        description="'pending' until the caregiver accepts (POST /caregivers/{link_id}/accept). A pending "
        "link gives no access to doses and sends no alerts."
    )
    created_at: datetime | None = Field(description="When the invite was sent (null on links before 0012).")
    accepted_at: datetime | None
    patient: PersonOut


class PatientInviteOut(BaseModel):
    """An invite the caregiver has not accepted yet.

    Only the patient's name and email, never their phone number or timezone: until the caregiver
    accepts, a pending link is meant to give no more than no link at all. One mistyped character in
    the email sends the invite to a stranger, and a stranger who declines should still learn nothing
    beyond who asked.
    """

    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID = Field(description="Link id, for POST /caregivers/{link_id}/accept or DELETE to decline.")
    notify_on_missed: bool
    status: CaregiverLinkStatus = Field(description="Always 'pending' here.")
    created_at: datetime | None = Field(description="When the invite was sent.")
    accepted_at: datetime | None
    patient: CaregiverPersonOut


class InviteOut(BaseModel):
    code: str = Field(description="Give this to the caregiver, e.g. ABCD-EFGH. Shown only now.")
    expires_at: datetime = Field(description="The code works until then (48 hours) and only once.")


class InviteAccept(BaseModel):
    code: str = Field(
        min_length=8, max_length=20, description="The patient's code; dashes and spaces are ignored."
    )
