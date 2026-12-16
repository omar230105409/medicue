import uuid
from datetime import UTC, date, datetime, timedelta

import pytest
import time_machine

from app.exceptions import Conflict
from app.main import app
from app.models import Caregiver
from app.routers import caregivers as caregivers_router
from app.services import caregiver_service
from tests.conftest import PASSWORD, make_user
from tests.factories import make_dose_log, make_link, make_slot_schedule

CAREGIVERS = "/api/v1/caregivers"
PERSON_FIELDS = {"id", "full_name", "email", "phone_number", "timezone"}
CAREGIVER_FIELDS = {"id", "full_name", "email"}  # no phone/timezone: the caregiver never consented


@pytest.fixture(scope="module", autouse=True)
def caregiver_routes():
    """Mount the caregivers router if main.py doesn't yet (a no-op once it does)."""
    if not any(getattr(route, "path", None) == f"{CAREGIVERS}/patients" for route in app.routes):
        app.include_router(caregivers_router.router, prefix="/api/v1")


def login(client, user) -> dict[str, str]:
    response = client.post("/api/v1/auth/login", json={"email": user.email, "password": PASSWORD})
    assert response.status_code == 200, response.text
    return {"Authorization": f"Bearer {response.json()['access_token']}"}


def at(value: str) -> datetime:
    return datetime.fromisoformat(value)


def rename(db, user, full_name: str, **extra):
    user.full_name = full_name
    for key, value in extra.items():
        setattr(user, key, value)
    db.commit()
    return user


def core(body):
    """A link (or list of links) without the consent fields from migration 0008, which must say the
    link is accepted."""
    if isinstance(body, list):
        return [core(item) for item in body]
    assert body.pop("status") == "accepted"
    body.pop("created_at")
    body.pop("accepted_at")
    return body


def caregiver_person(user) -> dict:
    return {"id": str(user.id), "full_name": user.full_name, "email": user.email}


def person(user) -> dict:
    return {
        "id": str(user.id),
        "full_name": user.full_name,
        "email": user.email,
        "phone_number": user.phone_number,
        "timezone": user.timezone,
    }


@pytest.fixture
def carer(db):
    return make_user(db, email="carer@example.com", role=2, phone_number="+201001234567")


@pytest.fixture
def stranger(db):
    return make_user(db, email="stranger@example.com", role=2)


@pytest.fixture
def link(db, user, carer):
    return make_link(db, user, carer)


# ---------------------------------------------------------------- login required


@pytest.mark.parametrize(
    ("method", "path"),
    [
        ("post", ""),
        ("get", ""),
        ("get", "/patients"),
        ("patch", f"/{uuid.uuid4()}"),
        ("delete", f"/{uuid.uuid4()}"),
        ("get", f"/patients/{uuid.uuid4()}/doses"),
        ("get", f"/patients/{uuid.uuid4()}/doses/today"),
        ("get", f"/patients/{uuid.uuid4()}/adherence"),
    ],
)
def test_login_required(client, method, path):
    response = client.request(method.upper(), f"{CAREGIVERS}{path}")
    assert response.status_code == 401
    assert response.json()["code"] == "NOT_AUTHENTICATED"


# ---------------------------------------------------------------- adding


def test_add_caregiver_by_email_in_any_case(client, db, user, auth_headers, carer):
    response = client.post(CAREGIVERS, json={"email": "CARER@Example.COM"}, headers=auth_headers)

    assert response.status_code == 201, response.text
    body = response.json()
    assert body["notify_on_missed"] is True
    assert body["caregiver"] == caregiver_person(carer)
    assert set(body["caregiver"]) == CAREGIVER_FIELDS
    link = db.get(Caregiver, uuid.UUID(body["id"]))
    assert (link.patient_id, link.caregiver_id, link.notify_on_missed) == (user.id, carer.id, True)


def test_add_caregiver_without_missed_alerts(client, auth_headers, carer):
    response = client.post(
        CAREGIVERS, json={"email": carer.email, "notify_on_missed": False}, headers=auth_headers
    )
    assert response.status_code == 201
    assert response.json()["notify_on_missed"] is False


def test_cannot_add_yourself(client, auth_headers):
    response = client.post(CAREGIVERS, json={"email": "Patient@Example.com"}, headers=auth_headers)
    assert response.status_code == 400
    assert response.json()["code"] == "CANNOT_ADD_SELF"


def test_unknown_email_is_not_found(client, auth_headers):
    response = client.post(CAREGIVERS, json={"email": "nobody@example.com"}, headers=auth_headers)
    assert response.status_code == 404
    assert response.json()["code"] == "USER_NOT_FOUND"


def test_invalid_email_is_rejected(client, auth_headers):
    response = client.post(CAREGIVERS, json={"email": "not-an-email"}, headers=auth_headers)
    assert response.status_code == 422
    assert response.json()["code"] == "VALIDATION_ERROR"


def test_adding_twice_conflicts(client, auth_headers, link, carer):
    response = client.post(CAREGIVERS, json={"email": carer.email}, headers=auth_headers)
    assert response.status_code == 409
    assert response.json()["code"] == "ALREADY_LINKED"


def test_add_race_on_same_link_conflicts(db, user, carer, link, monkeypatch):
    """If two requests pass the duplicate check together, the unique constraint still wins."""
    monkeypatch.setattr(caregiver_service, "_existing_link", lambda *args: None)

    with pytest.raises(Conflict) as excinfo:
        caregiver_service.add_caregiver(db, user, carer.email)

    assert excinfo.value.code == "ALREADY_LINKED"
    # Only the savepoint was rolled back: the session still works and the first link is intact.
    assert [row.id for row in caregiver_service.list_caregivers(db, user.id)] == [link.id]


def test_a_caregiver_account_can_be_a_patient_too(client, db, carer, stranger):
    response = client.post(CAREGIVERS, json={"email": stranger.email}, headers=login(client, carer))
    assert response.status_code == 201
    assert response.json()["caregiver"]["id"] == str(stranger.id)


# ---------------------------------------------------------------- lists


def test_patient_lists_caregivers_by_name(client, db, user, auth_headers, carer, stranger):
    rename(db, carer, "Zeinab")
    rename(db, stranger, "Ahmed")
    make_link(db, user, carer)
    make_link(db, user, stranger, notify_on_missed=False)
    make_link(db, carer, user)  # the other direction is not one of the patient's caregivers

    response = client.get(CAREGIVERS, headers=auth_headers)

    assert response.status_code == 200
    body = response.json()
    assert [item["caregiver"] for item in body] == [caregiver_person(stranger), caregiver_person(carer)]
    assert [item["notify_on_missed"] for item in body] == [False, True]


def test_caregiver_lists_patients(client, db, user, carer, stranger, link):
    rename(db, user, "Mona", timezone="Africa/Cairo", phone_number="+201112223334")
    rename(db, stranger, "Bassem")
    other = make_link(db, stranger, carer, notify_on_missed=False)
    headers = login(client, carer)

    response = client.get(f"{CAREGIVERS}/patients", headers=headers)

    assert response.status_code == 200
    assert core(response.json()) == [
        {"id": str(other.id), "notify_on_missed": False, "patient": person(stranger)},
        {"id": str(link.id), "notify_on_missed": True, "patient": person(user)},
    ]
    assert client.get(CAREGIVERS, headers=headers).json() == []


def test_lists_are_empty_without_links(client, auth_headers):
    assert client.get(CAREGIVERS, headers=auth_headers).json() == []
    assert client.get(f"{CAREGIVERS}/patients", headers=auth_headers).json() == []


# ---------------------------------------------------------------- update and remove


def test_patient_updates_link(client, db, auth_headers, link, carer):
    response = client.patch(f"{CAREGIVERS}/{link.id}", json={"notify_on_missed": False}, headers=auth_headers)

    assert response.status_code == 200
    assert core(response.json()) == {
        "id": str(link.id),
        "notify_on_missed": False,
        "caregiver": caregiver_person(carer),
    }
    db.refresh(link)
    assert link.notify_on_missed is False


def test_caregiver_updates_link(client, db, user, link, carer):
    link.notify_on_missed = False
    db.commit()

    response = client.patch(
        f"{CAREGIVERS}/{link.id}", json={"notify_on_missed": True}, headers=login(client, carer)
    )

    assert response.status_code == 200
    assert core(response.json()) == {"id": str(link.id), "notify_on_missed": True, "patient": person(user)}
    db.refresh(link)
    assert link.notify_on_missed is True


def test_update_requires_the_flag(client, auth_headers, link):
    response = client.patch(f"{CAREGIVERS}/{link.id}", json={}, headers=auth_headers)
    assert response.status_code == 422


@pytest.mark.parametrize("side", ["patient", "caregiver"])
def test_either_side_removes_link(client, db, user, carer, link, side):
    headers = login(client, user if side == "patient" else carer)

    response = client.delete(f"{CAREGIVERS}/{link.id}", headers=headers)

    assert response.status_code == 204
    assert response.content == b""
    db.expire_all()
    assert db.get(Caregiver, link.id) is None


def test_third_user_cannot_touch_link(client, db, stranger, link):
    headers = login(client, stranger)

    patch = client.patch(f"{CAREGIVERS}/{link.id}", json={"notify_on_missed": False}, headers=headers)
    delete = client.delete(f"{CAREGIVERS}/{link.id}", headers=headers)

    for response in (patch, delete):
        assert response.status_code == 404
        assert response.json()["code"] == "LINK_NOT_FOUND"
    db.refresh(link)
    assert link.notify_on_missed is True


@pytest.mark.parametrize("method", ["patch", "delete"])
def test_unknown_link_is_not_found(client, auth_headers, method):
    kwargs = {"json": {"notify_on_missed": False}} if method == "patch" else {}
    response = getattr(client, method)(f"{CAREGIVERS}/{uuid.uuid4()}", headers=auth_headers, **kwargs)
    assert response.status_code == 404
    assert response.json()["code"] == "LINK_NOT_FOUND"


def test_link_id_must_be_a_uuid(client, auth_headers):
    response = client.delete(f"{CAREGIVERS}/not-a-uuid", headers=auth_headers)
    assert response.status_code == 422


# ---------------------------------------------------------------- caregiver views of a patient


@pytest.fixture
def cairo_patient(db, user):
    """The patient lives in Cairo (UTC+2); the caregiver stays in UTC."""
    user.timezone = "Africa/Cairo"
    db.commit()
    return user


@pytest.fixture
def cairo_doses(db, cairo_patient) -> dict:
    """Local 26 Nov in Cairo = [25T22:00Z, 26T22:00Z); the UTC day would be [26T00:00Z, 27T00:00Z)."""
    schedule = make_slot_schedule(db, cairo_patient)
    return {
        "schedule": schedule,
        "cairo_25th": make_dose_log(db, schedule, at("2026-11-25T21:59:00+00:00"), status="missed"),
        "first": make_dose_log(db, schedule, at("2026-11-25T22:00:00+00:00"), status="taken"),
        "second": make_dose_log(db, schedule, at("2026-11-26T08:00:00+00:00"), status="missed"),
        "third": make_dose_log(db, schedule, at("2026-11-26T21:59:00+00:00")),
        "cairo_27th": make_dose_log(db, schedule, at("2026-11-26T22:00:00+00:00")),
    }


def dose_ids(response) -> list[str]:
    assert response.status_code == 200, response.text
    return [item["id"] for item in response.json()]


def expected(doses: dict, *keys) -> list[str]:
    return [str(doses[key].id) for key in keys]


def test_caregiver_sees_patients_today_in_patients_timezone(frozen_now, client, carer, link, cairo_doses):
    response = client.get(
        f"{CAREGIVERS}/patients/{link.patient_id}/doses/today", headers=login(client, carer)
    )

    assert dose_ids(response) == expected(cairo_doses, "first", "second", "third")
    assert [item["status"] for item in response.json()] == ["taken", "missed", "pending"]
    assert response.json()[0]["medicine_name"] == "Panadol"


def test_caregiver_sees_history_by_patients_local_days(frozen_now, client, carer, link, cairo_doses):
    headers = login(client, carer)
    path = f"{CAREGIVERS}/patients/{link.patient_id}/doses"

    one_day = client.get(path, params={"from": "2026-11-26", "to": "2026-11-26"}, headers=headers)
    default = client.get(path, headers=headers)
    missed = client.get(path, params={"from": "2026-11-20", "status": "missed"}, headers=headers)

    assert dose_ids(one_day) == expected(cairo_doses, "first", "second", "third")
    assert dose_ids(default) == expected(cairo_doses, "cairo_25th", "first", "second", "third")
    assert dose_ids(missed) == expected(cairo_doses, "cairo_25th", "second")


def test_caregiver_sees_adherence_by_patients_local_days(frozen_now, client, carer, link, cairo_doses):
    response = client.get(
        f"{CAREGIVERS}/patients/{link.patient_id}/adherence",
        params={"from": "2026-11-26", "to": "2026-11-26"},
        headers=login(client, carer),
    )

    assert response.status_code == 200, response.text
    body = response.json()
    assert (body["start_day"], body["end_day"]) == ("2026-11-26", "2026-11-26")
    assert (body["taken"], body["missed"], body["pending"], body["total"]) == (1, 1, 1, 2)
    assert body["adherence_percent"] == 50.0
    assert [item["medicine_id"] for item in body["by_medicine"]] == [str(cairo_doses["schedule"].medicine_id)]


def test_default_range_follows_patients_today(db, client, carer, link, cairo_patient):
    """At 23:00 UTC on 26 Nov it is already 27 Nov in Cairo, so the patient's week ends on the 27th."""
    with time_machine.travel(datetime(2026, 11, 26, 23, 0, tzinfo=UTC), tick=False):
        headers = login(client, carer)
        response = client.get(f"{CAREGIVERS}/patients/{link.patient_id}/adherence", headers=headers)

    assert response.status_code == 200
    assert (response.json()["start_day"], response.json()["end_day"]) == ("2026-11-21", "2026-11-27")


@pytest.mark.parametrize("path", ["/doses", "/doses/today", "/adherence"])
def test_unlinked_caregiver_gets_not_found(frozen_now, client, db, user, carer, stranger, path):
    make_link(db, carer, user)  # the reverse direction gives `user` no access to `carer`
    make_link(db, stranger, carer)
    headers = login(client, carer)

    for patient_id in (user.id, uuid.uuid4()):
        response = client.get(f"{CAREGIVERS}/patients/{patient_id}{path}", headers=headers)
        assert response.status_code == 404
        assert response.json()["code"] == "PATIENT_NOT_FOUND"


def test_patient_id_must_be_a_uuid(client, auth_headers):
    response = client.get(f"{CAREGIVERS}/patients/not-a-uuid/doses", headers=auth_headers)
    assert response.status_code == 422


def test_removing_link_revokes_access_at_once(frozen_now, client, user, carer, link, cairo_doses):
    carer_headers = login(client, carer)
    path = f"{CAREGIVERS}/patients/{user.id}/doses/today"
    assert client.get(path, headers=carer_headers).status_code == 200

    assert client.delete(f"{CAREGIVERS}/{link.id}", headers=login(client, user)).status_code == 204

    response = client.get(path, headers=carer_headers)
    assert response.status_code == 404
    assert response.json()["code"] == "PATIENT_NOT_FOUND"


@pytest.mark.parametrize("path", ["/doses", "/adherence"])
def test_range_limits(frozen_now, client, carer, link, path):
    headers = login(client, carer)
    url = f"{CAREGIVERS}/patients/{link.patient_id}{path}"
    start = date(2026, 1, 1)
    longest = {"from": str(start), "to": str(start + timedelta(days=91))}  # 92 days
    too_long = {"from": str(start), "to": str(start + timedelta(days=92))}
    backwards = {"from": "2026-11-20", "to": "2026-11-19"}

    assert client.get(url, params=longest, headers=headers).status_code == 200
    response = client.get(url, params=too_long, headers=headers)
    assert response.status_code == 400
    assert response.json()["code"] == "RANGE_TOO_LONG"
    response = client.get(url, params=backwards, headers=headers)
    assert response.status_code == 400
    assert response.json()["code"] == "INVALID_RANGE"
