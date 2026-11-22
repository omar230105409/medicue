"""Shared FastAPI dependencies used by every router."""

import uuid
from collections.abc import Callable

from fastapi import Depends, Header
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.constants import Role
from app.core.security import decode_access_token, verify_token_hash
from app.core.timeutil import utcnow
from app.database import get_db
from app.exceptions import Forbidden, Unauthorized
from app.models import Device, User

bearer_scheme = HTTPBearer(auto_error=False, description="JWT access token from /auth/login")


def get_current_user(
    credentials: HTTPAuthorizationCredentials | None = Depends(bearer_scheme),
    db: Session = Depends(get_db),
) -> User:
    if credentials is None:
        raise Unauthorized("Not logged in.")
    payload = decode_access_token(credentials.credentials)
    try:
        user_id = uuid.UUID(payload["sub"])
    except ValueError as exc:
        raise Unauthorized("Invalid access token.", code="TOKEN_INVALID") from exc
    user = db.get(User, user_id)
    if user is None:
        raise Unauthorized("Account no longer exists.", code="USER_NOT_FOUND")
    return user


def get_current_device(
    serial: str | None = Header(None, alias="X-Device-Serial", description="Bottle serial number"),
    secret: str | None = Header(None, alias="X-Device-Secret", description="Bottle secret from the firmware"),
    db: Session = Depends(get_db),
) -> Device:
    """Authenticate a bottle by its serial number and secret, and record that it was seen."""
    if not serial or not secret:
        raise Unauthorized("Device credentials are missing.", code="DEVICE_AUTH_FAILED")
    device = db.scalar(select(Device).where(Device.serial_number == serial.strip().upper()))
    if device is None or not verify_token_hash(secret, device.device_secret_hash):
        raise Unauthorized("Device credentials are wrong.", code="DEVICE_AUTH_FAILED")
    device.last_seen_at = utcnow()
    return device


def require_role(*roles: Role) -> Callable[..., User]:
    """Dependency factory: 403 unless the current user has one of the given roles."""
    allowed = {int(role) for role in roles}

    def checker(user: User = Depends(get_current_user)) -> User:
        if user.role not in allowed:
            raise Forbidden("Your account type cannot do this.", code="ROLE_NOT_ALLOWED")
        return user

    return checker
