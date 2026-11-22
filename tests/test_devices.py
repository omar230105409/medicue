from datetime import UTC, datetime, timedelta

from sqlalchemy import select

from app.models import Device, DoseLog, Schedule
from tests.conftest import make_user
from tests.factories import (
    PAIRING_CODE,
    make_device,
    make_dose_log,
    make_medicine,
    make_schedule,
    put_in_slot,
)

URL = "/api/v1/devices"


def pair(client, headers, serial="MC-TEST-0001", code=PAIRING_CODE, name=None):
    body = {"serial_number": serial, "pairing_code": code}
    if name:
        body["name"] = name
    return client.post(f"{URL}/pair", headers=headers, json=body)


# --- pairing --------------------------------------------------------------------------


def test_pair_bottle(client, db, user, auth_headers):
    device = make_device(db)
    response = pair(client, auth_headers, serial=" mc-test-0001 ", name="Dad's bottle")
    assert response.status_code == 200, response.text
    body = response.json()
    assert (body["name"], body["is_online"], body["last_seen_at"]) == ("Dad's bottle", False, None)
    db.expire_all()
    assert db.get(Device, device.id).owner_id == user.id
    assert db.get(Device, device.id).pairing_code_hash is None  # code can't be reused


def test_pair_wrong_code_or_serial_same_error(client, db, auth_headers):
    make_device(db)
    for serial, code in (("MC-TEST-0001", "000000"), ("MC-NOPE", PAIRING_CODE)):
        response = pair(client, auth_headers, serial=serial, code=code)
        assert response.status_code == 400
        assert response.json()["code"] == "PAIRING_FAILED"


def test_pair_code_used_once(client, db, auth_headers):
    make_device(db)
    assert pair(client, auth_headers).status_code == 200
    other = make_user(db, email="other@example.com")
    token = client.post("/api/v1/auth/login", json={"email": other.email, "password": "correct-horse-42"})
    response = pair(client, {"Authorization": f"Bearer {token.json()['access_token']}"})
    assert response.json()["code"] == "PAIRING_FAILED"


def test_pair_owned_device_with_code_is_conflict(client, db, auth_headers):
    """Defensive: a device that somehow still has a code while owned is not taken over."""
    stranger = make_user(db, email="stranger@example.com")
    make_device(db, owner=stranger)
    response = pair(client, auth_headers)
    assert response.status_code == 409
    assert response.json()["code"] == "DEVICE_ALREADY_PAIRED"


def test_pair_validation(client, auth_headers):
    for body in (
        {"serial_number": "MC-1", "pairing_code": "12345"},
        {"serial_number": "", "pairing_code": "123456"},
    ):
        assert client.post(f"{URL}/pair", headers=auth_headers, json=body).status_code == 422


# --- list / get / rename / online ----------------------------------------------------


def test_list_get_rename_and_online_status(client, db, user, auth_headers):
    device = make_device(db, owner=user)
    make_device(db, owner=make_user(db, email="x@example.com"), serial="MC-OTHER")

    assert [d["serial_number"] for d in client.get(URL, headers=auth_headers).json()] == ["MC-TEST-0001"]

    device.last_seen_at = datetime.now(UTC) - timedelta(minutes=5)
    db.commit()
    assert client.get(f"{URL}/{device.id}", headers=auth_headers).json()["is_online"] is True
    device.last_seen_at = datetime.now(UTC) - timedelta(minutes=11)
    db.commit()
    assert client.get(f"{URL}/{device.id}", headers=auth_headers).json()["is_online"] is False

    response = client.patch(f"{URL}/{device.id}", headers=auth_headers, json={"name": "Kitchen"})
    assert response.json()["name"] == "Kitchen"


def test_other_users_bottle_is_not_found(client, db, auth_headers):
    theirs = make_device(db, owner=make_user(db, email="x@example.com"))
    for method, path, extra in (
        ("get", "", {}),
        ("patch", "", {"json": {"name": "Mine"}}),
        ("delete", "", {}),
        ("get", "/slots", {}),
        ("put", "/slots/1", {"json": {"medicine_id": None}}),
    ):
        response = getattr(client, method)(f"{URL}/{theirs.id}{path}", headers=auth_headers, **extra)
        assert response.status_code == 404, (method, path)
        assert response.json()["code"] == "DEVICE_NOT_FOUND"


# --- slots ----------------------------------------------------------------------------


def test_assign_refill_and_empty_slot(client, db, user, auth_headers):
    device = make_device(db, owner=user)
    medicine = make_medicine(db, user, name="Panadol")

    response = client.put(
        f"{URL}/{device.id}/slots/1",
        headers=auth_headers,
        json={"medicine_id": str(medicine.id), "pills_remaining": 20},
    )
    assert response.status_code == 200
    assert (response.json()["medicine_name"], response.json()["pills_remaining"]) == ("Panadol", 20)

    same_again = client.put(
        f"{URL}/{device.id}/slots/1", headers=auth_headers, json={"medicine_id": str(medicine.id)}
    )
    assert same_again.json()["pills_remaining"] == 20  # unchanged when not sent

    refill = client.patch(
        f"{URL}/{device.id}/slots/1/refill", headers=auth_headers, json={"pills_remaining": 30}
    )
    assert refill.json()["pills_remaining"] == 30

    slots = client.get(f"{URL}/{device.id}/slots", headers=auth_headers).json()
    assert [s["slot_number"] for s in slots] == [1, 2, 3, 4]
    assert slots[1]["medicine_name"] is None

    emptied = client.put(f"{URL}/{device.id}/slots/1", headers=auth_headers, json={"medicine_id": None})
    assert (emptied.json()["medicine_id"], emptied.json()["pills_remaining"]) == (None, 0)


def test_slot_rules(client, db, user, auth_headers):
    device = make_device(db, owner=user)
    a = make_medicine(db, user, name="A")
    b = make_medicine(db, user, name="B")
    archived = make_medicine(db, user, name="Old", is_active=False)
    theirs = make_medicine(db, make_user(db, email="x@example.com"))
    put_in_slot(db, device.slots[0], a)

    def assign(slot, medicine_id):
        return client.put(
            f"{URL}/{device.id}/slots/{slot}", headers=auth_headers, json={"medicine_id": medicine_id}
        )

    assert assign(1, str(b.id)).json()["code"] == "SLOT_OCCUPIED"
    assert assign(2, str(a.id)).json()["code"] == "MEDICINE_IN_OTHER_SLOT"
    assert assign(2, str(archived.id)).json()["code"] == "MEDICINE_ARCHIVED"
    assert assign(2, str(theirs.id)).json()["code"] == "MEDICINE_NOT_FOUND"
    assert assign(9, str(b.id)).json()["code"] == "SLOT_NOT_FOUND"
    assert assign(0, str(b.id)).status_code == 422

    empty_refill = client.patch(
        f"{URL}/{device.id}/slots/2/refill", headers=auth_headers, json={"pills_remaining": 5}
    )
    assert empty_refill.json()["code"] == "SLOT_EMPTY"
    bad_refill = client.patch(
        f"{URL}/{device.id}/slots/1/refill", headers=auth_headers, json={"pills_remaining": -1}
    )
    assert bad_refill.status_code == 422


def test_emptying_a_slot_stops_its_schedules(frozen_now, client, db, user, auth_headers):
    device = make_device(db, owner=user)
    medicine = make_medicine(db, user)
    slot = put_in_slot(db, device.slots[0], medicine)
    schedule = make_schedule(db, medicine, slot)
    make_dose_log(db, schedule, datetime(2026, 11, 27, 6, 0, tzinfo=UTC))

    client.put(f"{URL}/{device.id}/slots/1", headers=auth_headers, json={"medicine_id": None})

    db.expire_all()
    assert db.get(Schedule, schedule.id).is_active is False
    assert db.scalars(select(DoseLog).where(DoseLog.schedule_id == schedule.id)).all() == []


# --- unpair ---------------------------------------------------------------------------


def test_unpair_clears_slots_so_next_owner_gets_nothing(frozen_now, client, db, user, auth_headers):
    device = make_device(db, owner=user)
    medicine = make_medicine(db, user)
    slot = put_in_slot(db, device.slots[0], medicine, pills=12)
    schedule = make_schedule(db, medicine, slot)
    taken = make_dose_log(db, schedule, datetime(2026, 11, 25, 6, 0, tzinfo=UTC), status="taken")
    make_dose_log(db, schedule, datetime(2026, 11, 27, 6, 0, tzinfo=UTC))

    assert client.delete(f"{URL}/{device.id}", headers=auth_headers).status_code == 204

    db.expire_all()
    fresh = db.get(Device, device.id)
    assert fresh.owner_id is None
    assert all(s.medicine_id is None and s.pills_remaining == 0 for s in fresh.slots)
    assert db.get(Schedule, schedule.id).is_active is False
    remaining = db.scalars(select(DoseLog).where(DoseLog.schedule_id == schedule.id)).all()
    assert [d.id for d in remaining] == [taken.id]
    assert client.get(URL, headers=auth_headers).json() == []


def test_unpair_bottle_without_slots(client, db, user, auth_headers):
    device = make_device(db, owner=user, slots=0)
    assert client.delete(f"{URL}/{device.id}", headers=auth_headers).status_code == 204
