"""Register, login, refresh-token rotation and logout.

Adapted from the first version by Amr Azzam (registration branch).
"""

from datetime import UTC, datetime, timedelta

from sqlalchemy import delete, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.config import settings
from app.core.security import (
    create_access_token,
    generate_refresh_token,
    hash_password,
    hash_token,
    verify_password,
)
from app.exceptions import BadRequest, Conflict, Unauthorized
from app.models import PushToken, RefreshToken, User, UserSettings
from app.schemas.auth import LoginRequest, RegisterRequest, TokenResponse

# A real bcrypt hash of a random string, so a login for an unknown email takes as long as a real one.
_DUMMY_HASH = hash_password("timing-equalizer-not-a-real-password")


def _now() -> datetime:
    return datetime.now(UTC)


def register_user(db: Session, data: RegisterRequest) -> User:
    if not data.consent:
        raise BadRequest("You must accept the data-use terms to create an account.", code="CONSENT_REQUIRED")
    email = data.email.lower()
    if db.scalar(select(User.id).where(User.email == email)) is not None:
        raise Conflict("This email is already registered.", code="EMAIL_TAKEN")

    user = User(
        email=email,
        password_hash=hash_password(data.password),
        full_name=data.full_name,
        timezone=data.timezone,
        phone_number=data.phone_number,
        role=data.role,
        consent_accepted_at=_now(),
    )
    user.settings = UserSettings()
    db.add(user)
    try:
        db.commit()
    except IntegrityError as exc:  # two registrations with the same email at the same moment
        db.rollback()
        raise Conflict("This email is already registered.", code="EMAIL_TAKEN") from exc
    db.refresh(user)
    return user


def _issue_tokens(db: Session, user: User) -> TokenResponse:
    raw = generate_refresh_token()
    db.add(
        RefreshToken(
            user_id=user.id,
            token_hash=hash_token(raw),
            expires_at=_now() + timedelta(days=settings.refresh_token_expire_days),
        )
    )
    db.commit()
    return TokenResponse(
        access_token=create_access_token(user.id, user.role),
        refresh_token=raw,
        expires_in=settings.access_token_expire_minutes * 60,
    )


def login(db: Session, data: LoginRequest) -> TokenResponse:
    user = db.scalar(select(User).where(User.email == data.email.lower()))
    if user is None:
        verify_password(data.password, _DUMMY_HASH)
        raise Unauthorized("Wrong email or password.", code="BAD_CREDENTIALS")
    if not verify_password(data.password, user.password_hash):
        raise Unauthorized("Wrong email or password.", code="BAD_CREDENTIALS")
    return _issue_tokens(db, user)


def revoke_all_sessions(db: Session, user_id) -> None:
    """Revoke every live refresh token of the user (log out everywhere) and forget their phones, so a
    lost or borrowed phone stops getting push alerts too. The caller commits."""
    db.execute(
        update(RefreshToken)
        .where(RefreshToken.user_id == user_id, RefreshToken.revoked_at.is_(None))
        .values(revoked_at=_now())
    )
    db.execute(delete(PushToken).where(PushToken.user_id == user_id))


def refresh(db: Session, raw_token: str) -> TokenResponse:
    """Swap a refresh token for a new pair. The old token is revoked (rotation).

    Presenting a token that was already revoked means it was copied: every session of
    that user is ended, and they must log in again.
    """
    row = db.scalar(
        select(RefreshToken).where(RefreshToken.token_hash == hash_token(raw_token)).with_for_update()
    )
    if row is None:
        raise Unauthorized("Invalid refresh token.", code="REFRESH_INVALID")
    if row.revoked_at is not None:
        revoke_all_sessions(db, row.user_id)
        db.commit()
        raise Unauthorized("This refresh token was already used. Please log in again.", code="REFRESH_REUSED")
    if row.expires_at <= _now():
        raise Unauthorized("Refresh token has expired. Please log in again.", code="REFRESH_EXPIRED")

    row.revoked_at = _now()
    return _issue_tokens(db, row.user)


def logout(db: Session, raw_token: str) -> None:
    """Revoke one refresh token. Unknown or already revoked tokens are ignored (logout is idempotent)."""
    row = db.scalar(select(RefreshToken).where(RefreshToken.token_hash == hash_token(raw_token)))
    if row is not None and row.revoked_at is None:
        row.revoked_at = _now()
        db.commit()
