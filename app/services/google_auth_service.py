"""Sign in with Google.

The app signs the user in with Google (google_sign_in, with our Web client id as serverClientId) and
sends us the ID token Google returns. We check it ourselves with Google's public keys: signature (RS256),
audience = one of our client ids, issuer = Google, not expired, and a verified email. Then:

* a user already linked to this Google account (users.google_sub) is logged in;
* a user with the same email who has no Google account yet is linked only after they enter that
  account's password once (GOOGLE_LINK_NEEDS_PASSWORD asks for it). MediCue never checked that whoever
  registered the email owns it, so linking straight away could hand the real owner an account someone
  else set up first, with that person's caregivers and bottles still attached. Someone who forgot the
  password resets it by email first, which proves they read the inbox;
* otherwise a new account is created, but only when the app sends the role and the consent, which the
  normal sign-up asks for too. Without them the answer is GOOGLE_SIGNUP_REQUIRED and the app asks.

A new Google account gets a random password nobody knows; "Forgot password" can set a real one.
"""

import logging
import secrets
from dataclasses import dataclass
from datetime import UTC, datetime

import jwt
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.config import settings
from app.core.security import hash_password, verify_password
from app.exceptions import BadRequest, Conflict, ServiceUnavailable, Unauthorized
from app.models import User, UserSettings
from app.schemas.auth import GoogleSignInRequest, TokenResponse
from app.services import auth_service

logger = logging.getLogger(__name__)

GOOGLE_CERTS_URL = "https://www.googleapis.com/oauth2/v3/certs"
GOOGLE_ISSUERS = ("accounts.google.com", "https://accounts.google.com")
CLOCK_SKEW_SECONDS = 60
FULL_NAME_MAX = 120

INVALID_TOKEN_MESSAGE = "Google sign-in failed. Please try again."

_jwks_client: jwt.PyJWKClient | None = None


@dataclass(frozen=True)
class GoogleIdentity:
    sub: str
    email: str
    name: str | None


def _jwks() -> jwt.PyJWKClient:
    """Google's signing keys, fetched on first use and cached for an hour (Google rotates them slowly)."""
    global _jwks_client
    if _jwks_client is None:
        _jwks_client = jwt.PyJWKClient(GOOGLE_CERTS_URL, cache_keys=True, lifespan=3600, timeout=10)
    return _jwks_client


def verify_id_token(token: str) -> GoogleIdentity:
    client_ids = settings.google_client_id_list
    if not client_ids:
        raise ServiceUnavailable(
            "Google sign-in is not set up on this server.", code="GOOGLE_SIGN_IN_DISABLED"
        )
    try:
        key = _jwks().get_signing_key_from_jwt(token).key
    except jwt.PyJWKClientConnectionError as exc:
        logger.warning("could not fetch Google's signing keys: %s", exc)
        raise ServiceUnavailable(
            "Couldn't reach Google to check the sign-in. Please try again.", code="GOOGLE_UNAVAILABLE"
        ) from exc
    except (jwt.PyJWKClientError, jwt.InvalidTokenError) as exc:
        raise Unauthorized(INVALID_TOKEN_MESSAGE, code="INVALID_GOOGLE_TOKEN") from exc
    try:
        claims = jwt.decode(
            token,
            key,
            algorithms=["RS256"],
            audience=client_ids,
            issuer=GOOGLE_ISSUERS,
            leeway=CLOCK_SKEW_SECONDS,
            options={"require": ["exp", "iat", "iss", "aud", "sub"]},
        )
    except jwt.InvalidTokenError as exc:
        raise Unauthorized(INVALID_TOKEN_MESSAGE, code="INVALID_GOOGLE_TOKEN") from exc

    email = claims.get("email")
    # Google sends a boolean; very old tokens used the string "true".
    if not email or str(claims.get("email_verified")).lower() != "true":
        raise Unauthorized(
            "This Google account has no verified email, so it can't be used to sign in.",
            code="GOOGLE_EMAIL_UNVERIFIED",
        )
    return GoogleIdentity(sub=str(claims["sub"]), email=email.lower(), name=claims.get("name"))


def _find_or_link(db: Session, identity: GoogleIdentity, password: str | None) -> User | None:
    user = db.scalar(select(User).where(User.google_sub == identity.sub))
    if user is not None:
        return user
    user = db.scalar(select(User).where(User.email == identity.email).with_for_update())
    if user is None:
        return None
    if user.google_sub is not None:  # the email's account is linked to another Google account
        raise Conflict(
            "This email's MediCue account is linked to a different Google account.",
            code="GOOGLE_ACCOUNT_MISMATCH",
        )
    if password is None:
        raise Conflict(
            "An account already uses this email. Enter its password once to link Google to it.",
            code="GOOGLE_LINK_NEEDS_PASSWORD",
        )
    if not verify_password(password, user.password_hash):
        raise Unauthorized("Wrong password for this account.", code="BAD_CREDENTIALS")
    user.google_sub = identity.sub
    db.commit()
    logger.info("Linked a Google account to existing user %s after a password check", user.id)
    return user


def _create(db: Session, identity: GoogleIdentity, data: GoogleSignInRequest) -> User:
    if data.role is None:
        raise BadRequest(
            "No MediCue account uses this Google account yet. Choose patient or caregiver and accept "
            "the data-use terms to create one.",
            code="GOOGLE_SIGNUP_REQUIRED",
        )
    if not data.consent:
        raise BadRequest("You must accept the data-use terms to create an account.", code="CONSENT_REQUIRED")
    name = (identity.name or "").strip() or identity.email.split("@")[0]
    user = User(
        email=identity.email,
        # Nobody knows this password; "Forgot password" sets a real one if the user wants it.
        password_hash=hash_password(secrets.token_urlsafe(32)),
        full_name=name[:FULL_NAME_MAX],
        timezone=data.timezone,
        role=data.role,
        consent_accepted_at=datetime.now(UTC),
        google_sub=identity.sub,
    )
    user.settings = UserSettings()
    db.add(user)
    db.commit()
    db.refresh(user)
    return user


def sign_in(db: Session, data: GoogleSignInRequest) -> TokenResponse:
    identity = verify_id_token(data.id_token)
    user = _find_or_link(db, identity, data.password)
    if user is None:
        try:
            user = _create(db, identity, data)
        except IntegrityError:
            # The same Google account signed up twice at the same moment: the other request won.
            db.rollback()
            user = _find_or_link(db, identity, data.password)
            if user is None:
                raise
    return auth_service.issue_tokens(db, user)
