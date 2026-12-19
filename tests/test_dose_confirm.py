"""POST /doses/{id}/confirm and the camera fields on DoseOut (patient and caregiver views)."""

from datetime import timedelta

import pytest
from sqlalchemy import select

from app.models import DoseLog, Notification, Slot
from app.services import notification_service
from tests.conftest import PASSWORD, make_user
from tests.factories import make_dose_log, make_link, make_slot_schedule

DOSES = "/api/v1/doses"


def mins(n: int) -> timedelta:
    return timedelta(minutes=n)


@pytest.fixture
def schedule(db, user):
    return make_slot_schedule(db, user, serial="MC-CONF-0001", name="Glucophage", pills_in_slot=20)


def flagged(db, schedule, scheduled_at, verified_by="camera", **extra) -> DoseLog:
    """A dose the bottle recorded but isn't sure about, with its dose_unconfirmed notification."""
    dose = make_dose_log(
        db,
        schedule,
        scheduled_at,
        status="taken",
        taken_at=scheduled_at + mins(2),
        source="device",
        verified_by=verified_by,
        confidence=0.6 if verified_by == "camera" else None,
        needs_confirmation=True,
        **extra,
    )
    notification_service.notify_dose_unconfirmed(db, dose)
    db.commit()
    return dose


def confirm(client, headers, dose, taken):
    return client.post(f"{DOSES}/{dose.id}/confirm", headers=headers, json={"taken": taken})


def login(client, person) -> dict[str, str]:
    response = client.post("/api/v1/auth/login", json={"email": person.email, "password": PASSWORD})
    return {"Authorization": f"Bearer {response.json()['access_token']}"}


def test_confirm_taken_keeps_the_take(frozen_now, client, db, auth_headers, schedule):
    dose = flagged(db, schedule, frozen_now - mins(10))

    response = confirm(client, auth_headers, dose, True)

    assert response.status_code == 200, response.text
    body = response.json()
    assert (body["status"], body["verified_by"], body["confidence"], body["needs_confirmation"]) == (
        "taken",
        "camera",
        0.6,
        False,
    )
    note = db.get(Notification, f"dose_unconfirmed:{dose.id}")
    db.refresh(note)
    assert note.read_at is not None  # the question is answered


def test_confirm_taken_without_a_verifier_becomes_app(frozen_now, client, db, auth_headers, schedule):
    dose = flagged(db, schedule, frozen_now - mins(10), verified_by=None)
    body = confirm(client, auth_headers, dose, True).json()
    assert (body["verified_by"], body["needs_confirmation"]) == ("app", False)


def test_reject_inside_the_window_reopens_the_dose(frozen_now, client, db, auth_headers, schedule):
    dose = flagged(db, schedule, frozen_now - mins(10), verified_by="device")  # the drawer rule took 1 pill
    schedule.slot.pills_remaining = 19
    db.commit()

    body = confirm(client, auth_headers, dose, False).json()

    assert (body["status"], body["taken_at"], body["source"]) == ("pending", None, None)
    assert (body["verified_by"], body["confidence"], body["needs_confirmation"]) == (None, None, False)
    db.expire_all()
    assert db.get(Slot, schedule.slot_id).pills_remaining == 20  # the pill goes back


def test_reject_a_camera_take_keeps_the_camera_count(frozen_now, client, db, auth_headers, schedule):
    dose = flagged(db, schedule, frozen_now - mins(10))
    assert confirm(client, auth_headers, dose, False).json()["status"] == "pending"
    db.expire_all()
    assert db.get(Slot, schedule.slot_id).pills_remaining == 20


def test_reject_after_the_window_is_missed_and_alerts(frozen_now, client, db, user, auth_headers, schedule):
    carer = make_user(db, email="carer@example.com", role=2)
    make_link(db, user, carer)
    dose = flagged(db, schedule, frozen_now - mins(120), verified_by="device")

    body = confirm(client, auth_headers, dose, False).json()

    assert (body["status"], body["source"], body["verified_by"], body["taken_at"]) == (
        "missed",
        "app",
        "app",
        None,
    )
    ids = set(db.scalars(select(Notification.id)))
    assert {f"dose_missed:{dose.id}", f"caregiver_missed:{dose.id}:{carer.id}"} <= ids


def test_confirm_a_dose_that_isnt_flagged_is_409(frozen_now, client, db, auth_headers, schedule):
    dose = make_dose_log(db, schedule, frozen_now - mins(10))
    response = confirm(client, auth_headers, dose, True)
    assert (response.status_code, response.json()["code"]) == (409, "DOSE_CONFIRMATION_NOT_NEEDED")


def test_only_the_patient_can_confirm(frozen_now, client, db, user, schedule):
    carer = make_user(db, email="carer@example.com", role=2)
    make_link(db, user, carer)
    dose = flagged(db, schedule, frozen_now - mins(10))
    response = confirm(client, login(client, carer), dose, True)
    assert (response.status_code, response.json()["code"]) == (404, "DOSE_NOT_FOUND")
    db.refresh(dose)
    assert dose.needs_confirmation is True


def test_confirm_needs_a_body(frozen_now, client, db, auth_headers, schedule):
    dose = flagged(db, schedule, frozen_now - mins(10))
    response = client.post(f"{DOSES}/{dose.id}/confirm", headers=auth_headers, json={})
    assert response.status_code == 422


def test_caregiver_sees_the_camera_fields(frozen_now, client, db, user, schedule):
    carer = make_user(db, email="carer@example.com", role=2)
    make_link(db, user, carer)
    flagged(db, schedule, frozen_now - mins(10))
    response = client.get(f"/api/v1/caregivers/patients/{user.id}/doses/today", headers=login(client, carer))
    assert response.status_code == 200, response.text
    [dose] = response.json()
    assert (dose["verified_by"], dose["confidence"], dose["needs_confirmation"]) == ("camera", 0.6, True)


def test_app_take_is_verified_by_app(frozen_now, client, db, auth_headers, schedule):
    dose = make_dose_log(db, schedule, frozen_now - mins(10))
    body = client.post(f"{DOSES}/{dose.id}/take", headers=auth_headers).json()
    assert (body["verified_by"], body["confidence"], body["needs_confirmation"]) == ("app", None, False)
