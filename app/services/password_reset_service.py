"""Forgot password: email a 6-digit code, then let the user set a new password with it.

* Only a SHA-256 hash of each code is stored (table password_reset_codes, migration 0005).
* The forgot-password answer never tells whether the email has an account.
* Asking again invalidates the earlier codes; at most CODES_PER_HOUR codes per user per hour.
* Only the newest unused, unexpired code counts. Every wrong guess is counted and the code is
  burnt after settings.password_reset_max_attempts misses (6 digits is guessable).
* Every reset failure gives the same INVALID_RESET_CODE answer, whatever was wrong.
* A successful reset revokes every refresh token of the user (log out everywhere).
"""

import hashlib
import hmac
import html
import logging
import secrets
from collections.abc import Callable
from contextlib import AbstractContextManager
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

from sqlalchemy import func, select, update
from sqlalchemy.orm import Session

from app.config import settings
from app.core.security import hash_password
from app.exceptions import BadRequest
from app.models import PasswordResetCode, User
from app.schemas.auth import ResetPasswordRequest
from app.services import email_service
from app.services.auth_service import revoke_all_sessions

logger = logging.getLogger(__name__)

CODES_PER_HOUR = 3
FORGOT_PASSWORD_MESSAGE = "If an account exists for this email, we have sent it a password reset code."
INVALID_CODE_MESSAGE = "The reset code is wrong or has expired. Check the email or ask for a new code."


@dataclass(frozen=True)
class OutgoingEmail:
    to_email: str
    to_name: str
    subject: str
    text: str
    html: str


def _now() -> datetime:
    return datetime.now(UTC)


def hash_code(code: str) -> str:
    """Keyed hash (HMAC-SHA256 with the server secret) of a reset code.

    A 6-digit code has only a million values, so a plain SHA-256 could be reversed from a leaked database
    in seconds; without the secret, the stored hash is useless.
    """
    return hmac.new(
        settings.jwt_secret.encode(), b"password-reset:" + code.encode(), hashlib.sha256
    ).hexdigest()


def generate_code() -> str:
    return f"{secrets.randbelow(1_000_000):06d}"


def build_reset_email(user: User, code: str) -> OutgoingEmail:
    minutes = settings.password_reset_code_minutes
    name = user.full_name
    text = (
        f"Hello {name},\n\n"
        f"Your MediCue password reset code is: {code}\n\n"
        f"Enter it in the MediCue app to choose a new password. The code expires in {minutes} minutes.\n\n"
        "If you did not ask to reset your password, you can ignore this email; "
        "your password will not change.\n\n"
        "The MediCue team"
    )
    body = (
        '<div style="font-family:Arial,sans-serif;font-size:15px;color:#222;max-width:480px">'
        f"<p>Hello {html.escape(name)},</p>"
        "<p>Your MediCue password reset code is:</p>"
        f'<p style="font-size:28px;font-weight:bold;letter-spacing:6px;margin:16px 0">{code}</p>'
        f"<p>Enter it in the MediCue app to choose a new password. "
        f"The code expires in {minutes} minutes.</p>"
        '<p style="color:#666">If you did not ask to reset your password, you can ignore this email; '
        "your password will not change.</p>"
        "<p>The MediCue team</p></div>"
    )
    return OutgoingEmail(
        to_email=user.email,
        to_name=name,
        subject="Your MediCue password reset code",
        text=text,
        html=body,
    )


def request_reset(db: Session, email: str) -> OutgoingEmail | None:
    """Create a code for the account with this email and return the email to send.

    Returns None (and sends nothing) for an unknown email or when the hourly limit is reached;
    the caller answers the same way in every case.
    """
    # Lock the user row so two simultaneous requests can't both pass the hourly limit below.
    user = db.scalar(select(User).where(User.email == email.lower()).with_for_update())
    if user is None:
        return None
    now = _now()
    sent_last_hour = db.scalar(
        select(func.count())
        .select_from(PasswordResetCode)
        .where(PasswordResetCode.user_id == user.id, PasswordResetCode.created_at > now - timedelta(hours=1))
    )
    if sent_last_hour >= CODES_PER_HOUR:
        logger.info("password reset for user %s skipped: %d codes in the last hour", user.id, sent_last_hour)
        return None

    # Only the newest code may be used: expire every earlier one that is still open.
    db.execute(
        update(PasswordResetCode)
        .where(
            PasswordResetCode.user_id == user.id,
            PasswordResetCode.used_at.is_(None),
            PasswordResetCode.expires_at > now,
        )
        .values(expires_at=now)
    )
    code = generate_code()
    db.add(
        PasswordResetCode(
            user_id=user.id,
            code_hash=hash_code(code),
            created_at=now,
            expires_at=now + timedelta(minutes=settings.password_reset_code_minutes),
        )
    )
    db.commit()
    return build_reset_email(user, code)


def request_and_deliver(session_factory: Callable[[], AbstractContextManager[Session]], email: str) -> None:
    """Background task behind POST /auth/forgot-password: create the code and send the email.

    Everything that depends on whether the account exists runs here, after the response, so the API
    answers known and unknown emails with the same work and the same timing.
    """
    with session_factory() as db:
        message = request_reset(db, email)
    if message is not None:
        deliver(message)


def deliver(message: OutgoingEmail) -> None:
    """Send the email; failures are logged and swallowed (the client already got its 202)."""
    try:
        email_service.send_email(
            message.to_email, message.to_name, message.subject, message.text, message.html
        )
    except email_service.EmailDeliveryError:
        logger.exception("password reset email could not be sent")


def _invalid() -> BadRequest:
    return BadRequest(INVALID_CODE_MESSAGE, code="INVALID_RESET_CODE")


def reset_password(db: Session, data: ResetPasswordRequest) -> None:
    """Check the code and set the new password. Raises BadRequest(INVALID_RESET_CODE) on any failure."""
    user = db.scalar(select(User).where(User.email == data.email.lower()))
    if user is None:
        raise _invalid()
    now = _now()
    row = db.scalar(
        select(PasswordResetCode)
        .where(
            PasswordResetCode.user_id == user.id,
            PasswordResetCode.used_at.is_(None),
            PasswordResetCode.expires_at > now,
        )
        .order_by(PasswordResetCode.created_at.desc())
        .limit(1)
        .with_for_update()
    )
    if row is None:
        raise _invalid()
    if not hmac.compare_digest(hash_code(data.code.strip()), row.code_hash):
        row.failed_attempts += 1
        if row.failed_attempts >= settings.password_reset_max_attempts:
            row.expires_at = now  # burnt: the user must ask for a new code
        db.commit()
        raise _invalid()

    user.password_hash = hash_password(data.new_password)
    row.used_at = now
    revoke_all_sessions(db, user.id)
    db.commit()
