"""Shared FastAPI dependencies used by every router."""

import uuid
from collections.abc import Callable

from fastapi import Depends
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from sqlalchemy.orm import Session

from app.constants import Role
from app.core.security import decode_access_token
from app.database import get_db
from app.exceptions import Forbidden, Unauthorized
from app.models import User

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


def require_role(*roles: Role) -> Callable[..., User]:
    """Dependency factory: 403 unless the current user has one of the given roles."""
    allowed = {int(role) for role in roles}

    def checker(user: User = Depends(get_current_user)) -> User:
        if user.role not in allowed:
            raise Forbidden("Your account type cannot do this.", code="ROLE_NOT_ALLOWED")
        return user

    return checker
