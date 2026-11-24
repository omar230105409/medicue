from datetime import UTC, datetime

from sqlalchemy import select

from app.models import DoseLog, Schedule
from tests.conftest import PASSWORD, make_user
from tests.factories import (
    PAIRING_CODE,
    make_device,
    make_dose_log,
    make_medicine,
    make_schedule,
    put_in_slot,
)

URL = "/api/v1/schedules"


def login(client, user) -> dict:
    body = client.post("/api/v1/auth/login", json={"email": user.email, "password": PASSWORD}).json()
    return {"Authorization": f"Bearer {body['access_token']}"}


def pending_times(db, schedule_id) -> list[datetime]:
    rows = db.scalars(
        select(DoseLog.scheduled_at)
        .where(DoseLog.schedule_id == schedule_id, DoseLog.status == "pending")
        .order_by(DoseLog.scheduled_at)
    )
    return [t.astimezone(UTC) for t in rows]


def utc(day: int, hour: int, minute: int = 0) -> datetime:
    return datetime(2026, 11, day, hour, minute, tzinfo=UTC)


def setup_bottle(db, user):
    device = make_device(db, owner=user, serial=f"MC-{user.email[:6].upper()}")
    medicine = make_medicine(db, user)
    slot = put_in_slot(db, device.slots[0], medicine)
    return device, medicine, slot


def body(medicine, slot, **overrides) -> dict:
    data = {
        "medicine_id": str(medicine.id),
        "slot_id": str(slot.id),
        "times": ["20:00", "08:00"],
        "start_date": "2026-11-01",
    }
    data.update(overrides)
    return data


# --- the Phase 2 "done when" flow, end to end through the API --------------------------


def test_phase2_flow_medicine_bottle_slot_schedule(frozen_now, client, db):
    patient = make_user(db, email="omar@example.com", timezone="Africa/Cairo")
    headers = login(client, patient)
    make_device(db)  # an unpaired test bottle from the seed script

    medicine = client.post("/api/v1/medicines", headers=headers, json={"name": "Panadol"}).json()
    device = client.post(
        "/api/v1/devices/pair",
        headers=headers,
        json={"serial_number": "MC-TEST-0001", "pairing_code": PAIRING_CODE},
    ).json()
    slot = client.put(
        f"/api/v1/devices/{device['id']}/slots/1",
        headers=headers,
        json={"medicine_id": medicine["id"], "pills_remaining": 30},
    ).json()
    response = client.post(
        URL,
        headers=headers,
        json={
            "medicine_id": medicine["id"],
            "slot_id": slot["id"],
            "times": ["08:00", "20:00"],
            "start_date": "2026-11-26",
        },
    )
    assert response.status_code == 201, response.text

    # Now = 12:00 in Cairo on 26 Nov (UTC+2): today's 08:00 is past, so 20:00 today + both tomorrow.
    assert pending_times(db, response.json()["id"]) == [utc(26, 18), utc(27, 6), utc(27, 18)]


# --- create ---------------------------------------------------------------------------


def test_create_returns_sorted_times_and_defaults(frozen_now, client, db, user, auth_headers):
    _, medicine, slot = setup_bottle(db, user)
    response = client.post(URL, headers=auth_headers, json=body(medicine, slot))
    assert response.status_code == 201
    out = response.json()
    assert out["times"] == ["08:00", "20:00"]
    assert out["days_of_week"] == [1, 2, 3, 4, 5, 6, 7]
    assert (out["every_n_days"], out["is_active"], out["end_date"]) == (1, True, None)
    # UTC user, now 10:00Z: 20:00 today, 08:00 + 20:00 tomorrow.
    assert pending_times(db, out["id"]) == [utc(26, 20), utc(27, 8), utc(27, 20)]


def test_create_validation(frozen_now, client, db, user, auth_headers):
    _, medicine, slot = setup_bottle(db, user)
    bad = [
        {"times": ["25:00"]},
        {"times": ["8:00"]},
        {"times": ["08:00", "08:00"]},
        {"times": []},
        {"days_of_week": [0]},
        {"days_of_week": [8]},
        {"days_of_week": [1, 1]},
        {"days_of_week": []},
        {"end_date": "2026-10-01"},
        {"every_n_days": 0},
        {"every_n_days": 31},
    ]
    for overrides in bad:
        response = client.post(URL, headers=auth_headers, json=body(medicine, slot, **overrides))
        assert response.status_code == 422, overrides


def test_create_ownership_and_slot_rules(frozen_now, client, db, user, auth_headers):
    device, medicine, slot = setup_bottle(db, user)
    other_medicine = make_medicine(db, user, name="Other")
    archived = make_medicine(db, user, name="Old", is_active=False)
    stranger = make_user(db, email="stranger@example.com")
    _, their_medicine, their_slot = setup_bottle(db, stranger)

    def create(**overrides):
        return client.post(URL, headers=auth_headers, json=body(medicine, slot, **overrides)).json()["code"]

    assert create(medicine_id=str(other_medicine.id)) == "SLOT_MEDICINE_MISMATCH"
    assert create(slot_id=str(device.slots[1].id)) == "SLOT_MEDICINE_MISMATCH"  # empty slot
    assert create(medicine_id=str(archived.id)) == "MEDICINE_ARCHIVED"
    assert create(medicine_id=str(their_medicine.id)) == "MEDICINE_NOT_FOUND"
    assert create(slot_id=str(their_slot.id)) == "SLOT_NOT_FOUND"


# --- read -----------------------------------------------------------------------------


def test_list_and_get(frozen_now, client, db, user, auth_headers):
    device, medicine, slot = setup_bottle(db, user)
    second = make_medicine(db, user, name="Second")
    second_slot = put_in_slot(db, device.slots[1], second)
    active = make_schedule(db, medicine, slot)
    paused = make_schedule(db, second, second_slot, is_active=False)
    stranger = make_user(db, email="stranger@example.com")
    _, their_medicine, their_slot = setup_bottle(db, stranger)
    theirs = make_schedule(db, their_medicine, their_slot)

    ids = {s["id"] for s in client.get(URL, headers=auth_headers).json()}
    assert ids == {str(active.id), str(paused.id)}
    only_active = client.get(URL, headers=auth_headers, params={"active_only": True}).json()
    assert [s["id"] for s in only_active] == [str(active.id)]
    by_medicine = client.get(URL, headers=auth_headers, params={"medicine_id": str(second.id)}).json()
    assert [s["id"] for s in by_medicine] == [str(paused.id)]

    assert client.get(f"{URL}/{active.id}", headers=auth_headers).json()["id"] == str(active.id)
    response = client.get(f"{URL}/{theirs.id}", headers=auth_headers)
    assert (response.status_code, response.json()["code"]) == (404, "SCHEDULE_NOT_FOUND")


# --- update ---------------------------------------------------------------------------


def test_update_rebuilds_future_doses_and_keeps_history(frozen_now, client, db, user, auth_headers):
    _, medicine, slot = setup_bottle(db, user)
    schedule_id = client.post(URL, headers=auth_headers, json=body(medicine, slot)).json()["id"]
    schedule = db.get(Schedule, schedule_id)
    taken = make_dose_log(db, schedule, utc(26, 8), status="taken")

    response = client.patch(f"{URL}/{schedule_id}", headers=auth_headers, json={"times": ["09:00", "21:00"]})
    assert response.status_code == 200
    assert pending_times(db, schedule_id) == [utc(26, 21), utc(27, 9), utc(27, 21)]
    db.expire_all()
    assert db.get(DoseLog, taken.id).status == "taken"


def test_update_dates_and_pause(frozen_now, client, db, user, auth_headers):
    _, medicine, slot = setup_bottle(db, user)
    schedule_id = client.post(URL, headers=auth_headers, json=body(medicine, slot)).json()["id"]

    bad = client.patch(f"{URL}/{schedule_id}", headers=auth_headers, json={"end_date": "2026-10-01"})
    assert (bad.status_code, bad.json()["code"]) == (400, "INVALID_DATES")

    ends_today = client.patch(f"{URL}/{schedule_id}", headers=auth_headers, json={"end_date": "2026-11-26"})
    assert ends_today.json()["end_date"] == "2026-11-26"
    assert pending_times(db, schedule_id) == [utc(26, 20)]

    cleared = client.patch(
        f"{URL}/{schedule_id}", headers=auth_headers, json={"end_date": None, "times": None}
    )
    assert (cleared.json()["end_date"], cleared.json()["times"]) == (None, ["08:00", "20:00"])

    paused = client.patch(f"{URL}/{schedule_id}", headers=auth_headers, json={"is_active": False})
    assert paused.json()["is_active"] is False
    assert pending_times(db, schedule_id) == []

    resumed = client.patch(f"{URL}/{schedule_id}", headers=auth_headers, json={"is_active": True})
    assert resumed.json()["is_active"] is True
    assert len(pending_times(db, schedule_id)) == 3


def test_cannot_resume_after_slot_changed(frozen_now, client, db, user, auth_headers):
    device, medicine, slot = setup_bottle(db, user)
    schedule = make_schedule(db, medicine, slot, is_active=False)
    slot.medicine_id = None
    db.commit()
    response = client.patch(f"{URL}/{schedule.id}", headers=auth_headers, json={"is_active": True})
    assert (response.status_code, response.json()["code"]) == (409, "SLOT_MEDICINE_MISMATCH")


def test_cannot_edit_schedule_of_archived_medicine(frozen_now, client, db, user, auth_headers):
    _, medicine, slot = setup_bottle(db, user)
    schedule = make_schedule(db, medicine, slot)
    medicine.is_active = False
    db.commit()
    response = client.patch(f"{URL}/{schedule.id}", headers=auth_headers, json={"times": ["10:00"]})
    assert response.json()["code"] == "MEDICINE_ARCHIVED"


# --- delete (archive) -----------------------------------------------------------------


def test_delete_stops_schedule_and_keeps_history(frozen_now, client, db, user, auth_headers):
    _, medicine, slot = setup_bottle(db, user)
    schedule_id = client.post(URL, headers=auth_headers, json=body(medicine, slot)).json()["id"]
    taken = make_dose_log(db, db.get(Schedule, schedule_id), utc(26, 8), status="taken")

    assert client.delete(f"{URL}/{schedule_id}", headers=auth_headers).status_code == 204

    db.expire_all()
    assert db.get(Schedule, schedule_id).is_active is False
    assert pending_times(db, schedule_id) == []
    assert db.get(DoseLog, taken.id) is not None


# --- timezone change ------------------------------------------------------------------


def test_changing_timezone_moves_upcoming_doses(frozen_now, client, db, user, auth_headers):
    _, medicine, slot = setup_bottle(db, user)
    schedule_id = client.post(URL, headers=auth_headers, json=body(medicine, slot)).json()["id"]
    assert pending_times(db, schedule_id)[0] == utc(26, 20)

    client.patch("/api/v1/users/me", headers=auth_headers, json={"timezone": "Africa/Cairo"})
    # 20:00 Cairo = 18:00Z; now is 12:00 in Cairo.
    assert pending_times(db, schedule_id) == [utc(26, 18), utc(27, 6), utc(27, 18)]
