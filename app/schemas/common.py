"""Reusable field types and validators."""

from typing import Annotated
from zoneinfo import available_timezones

from pydantic import AfterValidator, Field

_TIMEZONES = available_timezones()


def _check_timezone(value: str) -> str:
    if value not in _TIMEZONES:
        raise ValueError("Unknown timezone. Use an IANA name such as 'Africa/Cairo'.")
    return value


def _check_password_bytes(value: str) -> str:
    # bcrypt only uses the first 72 bytes; Arabic letters take 2 bytes each in UTF-8.
    if len(value.encode()) > 72:
        raise ValueError("Password is too long (at most 72 bytes).")
    return value


Timezone = Annotated[str, AfterValidator(_check_timezone)]
Password = Annotated[str, Field(min_length=8), AfterValidator(_check_password_bytes)]
PhoneNumber = Annotated[str, Field(pattern=r"^\+?[0-9]{7,15}$", max_length=20)]
FullName = Annotated[str, Field(min_length=1, max_length=120)]
