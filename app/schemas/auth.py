from typing import Literal

from pydantic import BaseModel, EmailStr, Field

from app.schemas.common import FullName, Password, PhoneNumber, Timezone


class RegisterRequest(BaseModel):
    email: EmailStr
    password: Password
    full_name: FullName
    timezone: Timezone = "UTC"
    phone_number: PhoneNumber | None = None
    role: Literal[1, 2] = Field(
        1, description="1 = patient, 2 = caregiver. Admin accounts are not self-registered."
    )
    consent: bool = Field(
        description="The user accepts that MediCue stores their health data (Law 151/2020). Must be true."
    )


class GoogleSignInRequest(BaseModel):
    id_token: str = Field(
        min_length=1,
        max_length=4096,
        description="The ID token Google gave the app (serverClientId = our Web client).",
    )
    role: Literal[1, 2] | None = Field(
        None,
        description="Only for a new account: 1 = patient, 2 = caregiver. Without it a new Google user gets "
        "400 GOOGLE_SIGNUP_REQUIRED, so the app can ask.",
    )
    consent: bool = Field(False, description="Only for a new account: must be true, as in /auth/register.")
    password: str | None = Field(
        None,
        max_length=128,
        description="Only to link Google to an existing password account with the same email: that "
        "account's password. Without it such a sign-in gets 409 GOOGLE_LINK_NEEDS_PASSWORD.",
    )
    timezone: Timezone = "UTC"


class LoginRequest(BaseModel):
    email: EmailStr
    password: str


class RefreshRequest(BaseModel):
    refresh_token: str = Field(min_length=1)


class LogoutRequest(BaseModel):
    refresh_token: str = Field(min_length=1)


class TokenResponse(BaseModel):
    access_token: str
    refresh_token: str
    token_type: Literal["bearer"] = "bearer"
    expires_in: int = Field(description="Access token lifetime in seconds.")


class ForgotPasswordRequest(BaseModel):
    email: EmailStr


class ForgotPasswordResponse(BaseModel):
    message: str


class ResetPasswordRequest(BaseModel):
    email: EmailStr
    code: str = Field(min_length=1, max_length=20, description="The 6-digit code from the email.")
    new_password: Password
