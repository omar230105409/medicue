from datetime import UTC, datetime, timedelta

import time_machine
from sqlalchemy import select

from app.models import RefreshToken, User, UserSettings
from tests.conftest import PASSWORD, make_user

REGISTER = "/api/v1/auth/register"
LOGIN = "/api/v1/auth/login"
REFRESH = "/api/v1/auth/refresh"
LOGOUT = "/api/v1/auth/logout"


def register_body(**overrides) -> dict:
    body = {
        "email": "New.User@Example.com",
        "password": PASSWORD,
        "full_name": "New User",
        "timezone": "Africa/Cairo",
        "phone_number": "+201001234567",
        "consent": True,
    }
    body.update(overrides)
    return body


# --- register -------------------------------------------------------------------------


def test_register_creates_user_and_default_settings(client, db):
    response = client.post(REGISTER, json=register_body())
    assert response.status_code == 201, response.text
    body = response.json()
    assert body["email"] == "new.user@example.com"  # stored lowercase
    assert body["role"] == 1
    assert body["timezone"] == "Africa/Cairo"
    assert "password" not in str(body) and "hash" not in str(body)

    user = db.scalar(select(User).where(User.email == "new.user@example.com"))
    assert user.consent_accepted_at is not None
    settings_row = db.get(UserSettings, user.id)
    assert (settings_row.snooze_min, settings_row.missed_after_min, settings_row.led_color) == (
        10,
        60,
        "blue",
    )


def test_register_as_caregiver(client):
    response = client.post(REGISTER, json=register_body(role=2))
    assert response.status_code == 201
    assert response.json()["role"] == 2


def test_register_duplicate_email_is_case_insensitive(client, user):
    response = client.post(REGISTER, json=register_body(email=user.email.upper()))
    assert response.status_code == 409
    assert response.json()["code"] == "EMAIL_TAKEN"


def test_register_requires_consent(client):
    response = client.post(REGISTER, json=register_body(consent=False))
    assert response.status_code == 400
    assert response.json()["code"] == "CONSENT_REQUIRED"


def test_register_race_on_same_email_returns_conflict(db, monkeypatch):
    """If two requests pass the email check together, the unique constraint still wins."""
    import pytest

    from app.exceptions import Conflict
    from app.schemas.auth import RegisterRequest
    from app.services import auth_service

    make_user(db, email="race@example.com")
    monkeypatch.setattr(db, "scalar", lambda *a, **k: None)  # pretend the pre-check saw nothing
    data = RegisterRequest(email="race@example.com", password=PASSWORD, full_name="X", consent=True)
    with pytest.raises(Conflict):
        auth_service.register_user(db, data)


def test_register_validation_errors(client):
    cases = [
        register_body(email="not-an-email"),
        register_body(password="short"),
        register_body(password="ك" * 40),  # 80 bytes: over bcrypt's 72-byte limit
        register_body(timezone="UTC+2"),
        register_body(phone_number="abc"),
        register_body(role=0),  # admin cannot self-register
        register_body(full_name=""),
        {k: v for k, v in register_body().items() if k != "consent"},
    ]
    for body in cases:
        response = client.post(REGISTER, json=body)
        assert response.status_code == 422, body
        assert response.json()["code"] == "VALIDATION_ERROR"


# --- login ----------------------------------------------------------------------------


def test_login_returns_token_pair(client, user):
    response = client.post(LOGIN, json={"email": user.email.upper(), "password": PASSWORD})
    assert response.status_code == 200
    body = response.json()
    assert body["token_type"] == "bearer"
    assert body["expires_in"] == 30 * 60
    assert body["access_token"] and body["refresh_token"]


def test_login_wrong_password(client, user):
    response = client.post(LOGIN, json={"email": user.email, "password": "wrong-password"})
    assert response.status_code == 401
    assert response.json()["code"] == "BAD_CREDENTIALS"
    assert response.headers["WWW-Authenticate"] == "Bearer"


def test_login_unknown_email_same_error(client):
    response = client.post(LOGIN, json={"email": "nobody@example.com", "password": PASSWORD})
    assert response.status_code == 401
    assert response.json()["code"] == "BAD_CREDENTIALS"


def test_refresh_token_stored_only_as_hash(db, tokens, user):
    rows = db.scalars(select(RefreshToken).where(RefreshToken.user_id == user.id)).all()
    assert len(rows) == 1
    assert rows[0].token_hash != tokens["refresh_token"]


# --- refresh --------------------------------------------------------------------------


def test_refresh_rotates_tokens(client, tokens):
    response = client.post(REFRESH, json={"refresh_token": tokens["refresh_token"]})
    assert response.status_code == 200
    new = response.json()
    assert new["refresh_token"] != tokens["refresh_token"]
    me = client.get("/api/v1/users/me", headers={"Authorization": f"Bearer {new['access_token']}"})
    assert me.status_code == 200


def test_reusing_old_refresh_token_revokes_every_session(client, tokens):
    second = client.post(REFRESH, json={"refresh_token": tokens["refresh_token"]}).json()

    reuse = client.post(REFRESH, json={"refresh_token": tokens["refresh_token"]})
    assert reuse.status_code == 401
    assert reuse.json()["code"] == "REFRESH_REUSED"

    # The token issued by the legitimate refresh is now dead too.
    after = client.post(REFRESH, json={"refresh_token": second["refresh_token"]})
    assert after.status_code == 401


def test_refresh_unknown_token(client):
    response = client.post(REFRESH, json={"refresh_token": "made-up"})
    assert response.status_code == 401
    assert response.json()["code"] == "REFRESH_INVALID"


def test_refresh_expired_token(client, tokens):
    with time_machine.travel(datetime.now(UTC) + timedelta(days=15)):
        response = client.post(REFRESH, json={"refresh_token": tokens["refresh_token"]})
    assert response.status_code == 401
    assert response.json()["code"] == "REFRESH_EXPIRED"


# --- logout ---------------------------------------------------------------------------


def test_logout_revokes_refresh_token_and_is_idempotent(client, tokens):
    assert client.post(LOGOUT, json={"refresh_token": tokens["refresh_token"]}).status_code == 204
    assert client.post(LOGOUT, json={"refresh_token": tokens["refresh_token"]}).status_code == 204
    assert client.post(LOGOUT, json={"refresh_token": "unknown"}).status_code == 204
    response = client.post(REFRESH, json={"refresh_token": tokens["refresh_token"]})
    assert response.status_code == 401
