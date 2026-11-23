import uuid

from pydantic import BaseModel, EmailStr, Field


class UserCreate(BaseModel):
    email: EmailStr
    password: str = Field(min_length=8, max_length=72)
    full_name: str = Field(min_length=1)
    timezone: str = "UTC"
    phone_number: str | None = None


class UserLogin(BaseModel):
    email: EmailStr
    password: str


class UserOut(BaseModel):
    id: uuid.UUID
    email: str
    full_name: str
    timezone: str
    role: int
    phone_number: str | None


class TokenOut(BaseModel):
    access_token: str
    token_type: str = "bearer"