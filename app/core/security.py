"""Password hashing, JWT access tokens and opaque token hashing.

Pure helpers with no database access, so they are easy to unit-test.
"""

import hashlib
import hmac
import secrets
import uuid
from datetime import UTC, datetime, timedelta

import jwt
from pwdlib import PasswordHash
from pwdlib.hashers.bcrypt import BcryptHasher

from app.config import settings
from app.exceptions import Unauthorized

# bcrypt, as agreed in the team design document. pwdlib replaces the unmaintained passlib.
_password_hash = PasswordHash((BcryptHasher(),))

ACCESS_TOKEN_TYPE = "access"


def hash_password(password: str) -> str:
    return _password_hash.hash(password)


def verify_password(password: str, password_hash: str) -> bool:
    try:
        return _password_hash.verify(password, password_hash)
    except Exception:  # malformed hash in the database: treat as a failed login, never a 500
        return False


def create_access_token(user_id: uuid.UUID, role: int, now: datetime | None = None) -> str:
    issued = now or datetime.now(UTC)
    payload = {
        "sub": str(user_id),
        "role": role,
        "type": ACCESS_TOKEN_TYPE,
        "iat": issued,
        "exp": issued + timedelta(minutes=settings.access_token_expire_minutes),
    }
    return jwt.encode(payload, settings.jwt_secret, algorithm=settings.jwt_algorithm)


def decode_access_token(token: str) -> dict:
    """Return the payload, or raise Unauthorized if the token is invalid, expired or not an access token."""
    try:
        payload = jwt.decode(
            token,
            settings.jwt_secret,
            algorithms=[settings.jwt_algorithm],
            options={"require": ["sub", "exp", "type"]},
        )
    except jwt.ExpiredSignatureError as exc:
        raise Unauthorized("Access token has expired.", code="TOKEN_EXPIRED") from exc
    except jwt.InvalidTokenError as exc:
        raise Unauthorized("Invalid access token.", code="TOKEN_INVALID") from exc
    if payload.get("type") != ACCESS_TOKEN_TYPE:
        raise Unauthorized("Invalid access token.", code="TOKEN_INVALID")
    return payload


def generate_refresh_token() -> str:
    return secrets.token_urlsafe(48)


def hash_token(value: str) -> str:
    """SHA-256 hex digest, for refresh tokens, device secrets and pairing codes (all high-entropy)."""
    return hashlib.sha256(value.encode()).hexdigest()


def verify_token_hash(value: str, expected_hash: str) -> bool:
    return hmac.compare_digest(hash_token(value), expected_hash)
