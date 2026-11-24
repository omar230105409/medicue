from datetime import UTC, datetime, timedelta

import time_machine
from fastapi import Depends

from app.constants import Role
from app.core.deps import require_role
from app.main import app
from app.models import Device, RefreshToken, User, UserSettings
from tests.conftest import make_user

ME = "/api/v1/users/me"
SETTINGS = "/api/v1/users/me/settings"


# --- access control on /users/me ------------------------------------------------------


def test_me_requires_login(client):
    response = client.get(ME)
    assert response.status_code == 401
    assert response.json()["code"] == "NOT_AUTHENTICATED"


def test_me_rejects_bad_and_expired_tokens(client, tokens):
    assert client.get(ME, headers={"Authorization": "Bearer nonsense"}).json()["code"] == "TOKEN_INVALID"
    with time_machine.travel(datetime.now(UTC) + timedelta(minutes=31)):
        response = client.get(ME, headers={"Authorization": f"Bearer {tokens['access_token']}"})
    assert response.status_code == 401
    assert response.json()["code"] == "TOKEN_EXPIRED"


def test_token_for_deleted_user_is_rejected(client, db, user, auth_headers):
    db.delete(user)
    db.commit()
    response = client.get(ME, headers=auth_headers)
    assert response.status_code == 401
    assert response.json()["code"] == "USER_NOT_FOUND"


def test_token_with_non_uuid_subject_is_rejected(client):
    import jwt

    from app.config import settings

    token = jwt.encode({"sub": "not-a-uuid", "type": "access", "exp": 9999999999}, settings.jwt_secret)
    response = client.get(ME, headers={"Authorization": f"Bearer {token}"})
    assert response.status_code == 401
    assert response.json()["code"] == "TOKEN_INVALID"


# --- profile --------------------------------------------------------------------------


def test_get_me(client, user, auth_headers):
    response = client.get(ME, headers=auth_headers)
    assert response.status_code == 200
    assert response.json()["id"] == str(user.id)


def test_update_me(client, auth_headers):
    response = client.patch(
        ME,
        headers=auth_headers,
        json={"full_name": "Omar", "timezone": "Africa/Cairo", "phone_number": "01001234567"},
    )
    assert response.status_code == 200
    body = response.json()
    assert (body["full_name"], body["timezone"], body["phone_number"]) == (
        "Omar",
        "Africa/Cairo",
        "01001234567",
    )


def test_update_me_null_keeps_required_fields_and_clears_phone(client, auth_headers):
    client.patch(ME, headers=auth_headers, json={"phone_number": "01001234567"})
    response = client.patch(ME, headers=auth_headers, json={"full_name": None, "phone_number": None})
    assert response.status_code == 200
    assert response.json()["full_name"] == "Test User"
    assert response.json()["phone_number"] is None


def test_update_me_rejects_bad_timezone(client, auth_headers):
    response = client.patch(ME, headers=auth_headers, json={"timezone": "Mars/Base"})
    assert response.status_code == 422


def test_delete_me_removes_data_and_unpairs_bottle(client, db, user, auth_headers):
    device = Device(serial_number="MC-TEST-1", owner_id=user.id, device_secret_hash="x")
    db.add(device)
    db.commit()

    assert client.delete(ME, headers=auth_headers).status_code == 204

    db.expire_all()
    assert db.get(User, user.id) is None
    assert db.get(UserSettings, user.id) is None
    assert db.query(RefreshToken).filter_by(user_id=user.id).count() == 0
    assert db.get(Device, device.id).owner_id is None  # bottle kept, just unpaired


# --- settings -------------------------------------------------------------------------


def test_get_default_settings(client, auth_headers):
    response = client.get(SETTINGS, headers=auth_headers)
    assert response.status_code == 200
    assert response.json() == {
        "snooze_min": 10,
        "missed_after_min": 60,
        "low_supply_pills": 5,
        "buzzer": True,
        "led_color": "blue",
        "quiet_hours_start": None,
        "quiet_hours_end": None,
    }


def test_settings_created_if_missing(client, db, user, auth_headers):
    db.delete(user.settings)
    db.commit()
    db.expire_all()
    response = client.get(SETTINGS, headers=auth_headers)
    assert response.status_code == 200
    assert response.json()["snooze_min"] == 10


def test_partial_settings_update(client, auth_headers):
    response = client.put(
        SETTINGS, headers=auth_headers, json={"snooze_min": 5, "buzzer": False, "led_color": None}
    )
    assert response.status_code == 200
    body = response.json()
    assert (body["snooze_min"], body["buzzer"], body["led_color"], body["missed_after_min"]) == (
        5,
        False,
        "blue",
        60,
    )


def test_quiet_hours_set_and_clear(client, auth_headers):
    response = client.put(
        SETTINGS, headers=auth_headers, json={"quiet_hours_start": "22:00", "quiet_hours_end": "07:00"}
    )
    assert response.json()["quiet_hours_start"] == "22:00:00"
    response = client.put(
        SETTINGS, headers=auth_headers, json={"quiet_hours_start": None, "quiet_hours_end": None}
    )
    assert response.json()["quiet_hours_start"] is None


def test_settings_validation(client, auth_headers):
    bad = [
        {"snooze_min": 0},
        {"missed_after_min": 10},
        {"missed_after_min": 500},
        {"low_supply_pills": -1},
        {"led_color": "Blue!"},
        {"quiet_hours_start": "22:00"},
        {"quiet_hours_start": "22:00", "quiet_hours_end": None},
    ]
    for body in bad:
        assert client.put(SETTINGS, headers=auth_headers, json=body).status_code == 422, body


# --- roles ----------------------------------------------------------------------------


def test_require_role(client, db):
    @app.get("/test-only/caregivers")
    def caregivers_only(user=Depends(require_role(Role.CAREGIVER))):
        return {"ok": True}

    try:
        caregiver = make_user(db, email="cg@example.com", role=2)
        patient = make_user(db, email="pt@example.com", role=1)
        for account, expected in ((caregiver, 200), (patient, 403)):
            token = client.post(
                "/api/v1/auth/login", json={"email": account.email, "password": "correct-horse-42"}
            ).json()["access_token"]
            response = client.get("/test-only/caregivers", headers={"Authorization": f"Bearer {token}"})
            assert response.status_code == expected
        assert response.json()["code"] == "ROLE_NOT_ALLOWED"
    finally:
        app.router.routes = [
            r for r in app.router.routes if getattr(r, "path", "") != "/test-only/caregivers"
        ]


# --- ops ------------------------------------------------------------------------------


def test_health(client):
    assert client.get("/api/v1/health").json() == {"status": "ok"}
    assert client.get("/health").json() == {"status": "ok"}
