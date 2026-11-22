from datetime import UTC, datetime

from sqlalchemy import select

from app.models import DoseLog, Medicine, Schedule, Slot
from tests.conftest import make_user
from tests.factories import (
    make_catalog_item,
    make_device,
    make_dose_log,
    make_medicine,
    make_schedule,
    put_in_slot,
)

URL = "/api/v1/medicines"


def test_create_typed_medicine(client, auth_headers):
    response = client.post(URL, headers=auth_headers, json={"name": "Concor 5", "pills_amount_taken": 1})
    assert response.status_code == 201
    body = response.json()
    assert (body["name"], body["is_active"], body["catalog_id"]) == ("Concor 5", True, None)


def test_create_from_catalog_copies_name_and_strength(client, db, auth_headers):
    item = make_catalog_item(db, "Glucophage", "Metformin", strength="500 mg")
    response = client.post(URL, headers=auth_headers, json={"catalog_id": item.id, "pills_amount_taken": 2})
    assert response.status_code == 201
    assert response.json()["name"] == "Glucophage 500 mg"

    no_strength = make_catalog_item(db, "Panadol", "Paracetamol")
    response = client.post(URL, headers=auth_headers, json={"catalog_id": no_strength.id})
    assert response.json()["name"] == "Panadol"

    named = client.post(URL, headers=auth_headers, json={"catalog_id": item.id, "name": "My metformin"})
    assert named.json()["name"] == "My metformin"


def test_create_from_unknown_catalog_item(client, auth_headers):
    response = client.post(URL, headers=auth_headers, json={"catalog_id": 999999})
    assert response.status_code == 404
    assert response.json()["code"] == "CATALOG_ITEM_NOT_FOUND"


def test_create_validation(client, auth_headers):
    for body in (
        {},
        {"name": ""},
        {"name": "X", "pills_amount_taken": 0},
        {"name": "X", "pills_amount_taken": 21},
    ):
        assert client.post(URL, headers=auth_headers, json=body).status_code == 422, body


def test_list_get_update(client, db, user, auth_headers):
    medicine = make_medicine(db, user, name="Panadol")
    make_medicine(db, user, name="Aspocid", is_active=False)
    assert [m["name"] for m in client.get(URL, headers=auth_headers).json()] == ["Panadol"]
    everything = client.get(URL, headers=auth_headers, params={"include_archived": True}).json()
    assert {m["name"] for m in everything} == {"Panadol", "Aspocid"}

    assert client.get(f"{URL}/{medicine.id}", headers=auth_headers).json()["name"] == "Panadol"

    response = client.patch(
        f"{URL}/{medicine.id}", headers=auth_headers, json={"notes": "after food", "pills_amount_taken": 2}
    )
    assert (response.json()["notes"], response.json()["pills_amount_taken"]) == ("after food", 2)
    response = client.patch(f"{URL}/{medicine.id}", headers=auth_headers, json={"name": None, "notes": None})
    assert (response.json()["name"], response.json()["notes"]) == ("Panadol", None)


def test_other_users_medicine_is_not_found(client, db, auth_headers):
    stranger = make_user(db, email="stranger@example.com")
    theirs = make_medicine(db, stranger)
    for method, extra in (("get", {}), ("patch", {"json": {"notes": "x"}}), ("delete", {})):
        response = getattr(client, method)(f"{URL}/{theirs.id}", headers=auth_headers, **extra)
        assert response.status_code == 404
        assert response.json()["code"] == "MEDICINE_NOT_FOUND"


def test_archive_keeps_history_and_frees_slot(frozen_now, client, db, user, auth_headers):
    device = make_device(db, owner=user)
    medicine = make_medicine(db, user)
    slot = put_in_slot(db, device.slots[0], medicine)
    schedule = make_schedule(db, medicine, slot, times=["08:00", "20:00"])
    past = make_dose_log(db, schedule, datetime(2026, 11, 25, 8, 0, tzinfo=UTC), status="taken")
    make_dose_log(db, schedule, datetime(2026, 11, 26, 20, 0, tzinfo=UTC))  # future pending

    assert client.delete(f"{URL}/{medicine.id}", headers=auth_headers).status_code == 204
    assert client.delete(f"{URL}/{medicine.id}", headers=auth_headers).status_code == 204  # idempotent

    db.expire_all()
    assert db.get(Medicine, medicine.id).is_active is False
    assert db.get(Medicine, medicine.id).archived_at is not None
    assert db.get(Schedule, schedule.id).is_active is False
    assert db.get(Slot, slot.id).medicine_id is None
    doses = db.scalars(select(DoseLog).where(DoseLog.schedule_id == schedule.id)).all()
    assert [d.id for d in doses] == [past.id]  # history kept, future pending dropped

    response = client.patch(f"{URL}/{medicine.id}", headers=auth_headers, json={"notes": "x"})
    assert response.status_code == 409
    assert response.json()["code"] == "MEDICINE_ARCHIVED"


def test_medicines_require_login(client):
    assert client.get(URL).status_code == 401
