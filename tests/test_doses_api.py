import uuid
from datetime import date, datetime, timedelta

import pytest

from app.main import app
from app.routers import doses as doses_router
from tests.conftest import make_user
from tests.factories import make_dose_log, make_slot_schedule

DOSES = "/api/v1/doses"
DOSE_FIELDS = {
    "id",
    "schedule_id",
    "medicine_id",
    "medicine_name",
    "slot_number",
    "scheduled_at",
    "window_end",
    "taken_at",
    "status",
    "source",
    "verified_by",
    "confidence",
    "needs_confirmation",
    "snooze_count",
    "snoozed_until",
}


@pytest.fixture(scope="module", autouse=True)
def dose_routes():
    """Mount the doses router if main.py doesn't yet (a no-op once it does)."""
    if not any(getattr(route, "path", None) == f"{DOSES}/today" for route in app.routes):
        app.include_router(doses_router.router, prefix="/api/v1")


def mins(n: float) -> timedelta:
    return timedelta(minutes=n)


def at(value: str) -> datetime:
    return datetime.fromisoformat(value)


@pytest.fixture
def schedule(db, user):
    return make_slot_schedule(db, user)


# ---------------------------------------------------------------- login and ownership


@pytest.mark.parametrize(
    ("method", "path"),
    [
        ("get", "/today"),
        ("get", ""),
        ("get", "/adherence"),
        ("post", f"/{uuid.uuid4()}/take"),
        ("post", f"/{uuid.uuid4()}/skip"),
    ],
)
def test_login_required(client, method, path):
    response = getattr(client, method)(f"{DOSES}{path}")
    assert response.status_code == 401
    assert response.json()["code"] == "NOT_AUTHENTICATED"


@pytest.mark.parametrize("action", ["take", "skip"])
def test_another_users_dose_is_not_found(frozen_now, client, db, auth_headers, action):
    stranger = make_user(db, email="stranger@example.com")
    dose = make_dose_log(db, make_slot_schedule(db, stranger, serial="MC-OTHER-01"), frozen_now)

    response = client.post(f"{DOSES}/{dose.id}/{action}", headers=auth_headers)

    assert response.status_code == 404
    assert response.json()["code"] == "DOSE_NOT_FOUND"
    db.refresh(dose)
    assert dose.status == "pending"


@pytest.mark.parametrize("action", ["take", "skip"])
def test_unknown_dose_is_not_found(client, auth_headers, action):
    response = client.post(f"{DOSES}/{uuid.uuid4()}/{action}", headers=auth_headers)
    assert response.status_code == 404
    assert response.json()["code"] == "DOSE_NOT_FOUND"


def test_dose_id_must_be_a_uuid(client, auth_headers):
    assert client.post(f"{DOSES}/not-a-uuid/take", headers=auth_headers).status_code == 422


# ---------------------------------------------------------------- take


def test_take_on_time(frozen_now, client, db, auth_headers, schedule):
    dose = make_dose_log(db, schedule, frozen_now - mins(10))

    response = client.post(f"{DOSES}/{dose.id}/take", headers=auth_headers)

    assert response.status_code == 200, response.text
    body = response.json()
    assert set(body) == DOSE_FIELDS
    assert body["id"] == str(dose.id)
    assert body["schedule_id"] == str(schedule.id)
    assert body["medicine_id"] == str(schedule.medicine_id)
    assert body["medicine_name"] == "Panadol"
    assert body["slot_number"] == 1
    assert at(body["scheduled_at"]) == frozen_now - mins(10)
    assert at(body["window_end"]) == frozen_now + mins(50)
    assert at(body["taken_at"]) == frozen_now
    assert (body["status"], body["source"]) == ("taken", "app")
    db.refresh(schedule.slot)
    assert schedule.slot.pills_remaining == 29


def test_take_late(frozen_now, client, db, auth_headers, schedule):
    dose = make_dose_log(db, schedule, frozen_now - mins(45))
    response = client.post(f"{DOSES}/{dose.id}/take", headers=auth_headers)
    assert response.status_code == 200
    assert response.json()["status"] == "late"


def test_take_after_the_window_closed(frozen_now, client, db, auth_headers, schedule):
    dose = make_dose_log(db, schedule, frozen_now - mins(61))
    response = client.post(f"{DOSES}/{dose.id}/take", headers=auth_headers)
    assert response.status_code == 409
    assert response.json()["code"] == "DOSE_WINDOW_CLOSED"


def test_take_twice(frozen_now, client, db, auth_headers, schedule):
    dose = make_dose_log(db, schedule, frozen_now)
    assert client.post(f"{DOSES}/{dose.id}/take", headers=auth_headers).status_code == 200

    response = client.post(f"{DOSES}/{dose.id}/take", headers=auth_headers)

    assert response.status_code == 409
    assert response.json()["code"] == "DOSE_ALREADY_RECORDED"
    db.refresh(schedule.slot)
    assert schedule.slot.pills_remaining == 29


# ---------------------------------------------------------------- skip


def test_skip(frozen_now, client, db, auth_headers, schedule):
    dose = make_dose_log(db, schedule, frozen_now + mins(30))

    response = client.post(f"{DOSES}/{dose.id}/skip", headers=auth_headers)

    assert response.status_code == 200
    body = response.json()
    assert (body["status"], body["source"], body["taken_at"]) == ("skipped", "app", None)
    second = client.post(f"{DOSES}/{dose.id}/skip", headers=auth_headers)
    assert second.status_code == 409
    assert second.json()["code"] == "DOSE_ALREADY_RECORDED"


# ---------------------------------------------------------------- today


def test_today_is_empty_without_doses(frozen_now, client, auth_headers):
    response = client.get(f"{DOSES}/today", headers=auth_headers)
    assert response.status_code == 200
    assert response.json() == []


def test_today_in_cairo(frozen_now, client, db, user, auth_headers, schedule):
    user.timezone = "Africa/Cairo"
    db.commit()
    # local 26 Nov in Cairo (UTC+2) = [25T22:00Z, 26T22:00Z)
    make_dose_log(db, schedule, at("2026-11-25T21:59:00+00:00"))
    first = make_dose_log(db, schedule, at("2026-11-25T22:00:00+00:00"), status="taken")
    second = make_dose_log(db, schedule, at("2026-11-26T21:59:00+00:00"))
    make_dose_log(db, schedule, at("2026-11-26T22:00:00+00:00"))

    response = client.get(f"{DOSES}/today", headers=auth_headers)

    assert response.status_code == 200
    body = response.json()
    assert [item["id"] for item in body] == [str(first.id), str(second.id)]
    assert [item["status"] for item in body] == ["taken", "pending"]
    # 21:59 and 22:00 are one minute apart, so the half-gap caps the earlier window
    assert at(body[1]["window_end"]) == at("2026-11-26T21:59:30+00:00")


# ---------------------------------------------------------------- history


@pytest.fixture
def week(db, schedule) -> dict[str, object]:
    """UTC user; FROZEN_NOW is 26 Nov, so the default range is 20..26 Nov."""
    return {
        "too_old": make_dose_log(db, schedule, at("2026-11-19T23:59:00+00:00"), status="missed"),
        "first": make_dose_log(db, schedule, at("2026-11-20T00:00:00+00:00"), status="taken"),
        "middle": make_dose_log(db, schedule, at("2026-11-23T08:00:00+00:00"), status="missed"),
        "last": make_dose_log(db, schedule, at("2026-11-26T23:59:00+00:00")),
        "tomorrow": make_dose_log(db, schedule, at("2026-11-27T00:00:00+00:00")),
    }


def ids(response, week, *keys) -> tuple[list[str], list[str]]:
    assert response.status_code == 200, response.text
    return [item["id"] for item in response.json()], [str(week[key].id) for key in keys]


def test_history_defaults_to_the_last_seven_days(frozen_now, client, auth_headers, week):
    got, expected = ids(client.get(DOSES, headers=auth_headers), week, "first", "middle", "last")
    assert got == expected


def test_history_with_explicit_range(frozen_now, client, auth_headers, week):
    params = {"from": "2026-11-19", "to": "2026-11-23"}
    got, expected = ids(
        client.get(DOSES, params=params, headers=auth_headers), week, "too_old", "first", "middle"
    )
    assert got == expected


def test_history_with_only_to(frozen_now, client, auth_headers, week):
    got, expected = ids(
        client.get(DOSES, params={"to": "2026-11-25"}, headers=auth_headers),
        week,
        "too_old",
        "first",
        "middle",
    )
    assert got == expected  # 19..25 Nov


def test_history_with_only_from(frozen_now, client, auth_headers, week):
    got, expected = ids(
        client.get(DOSES, params={"from": "2026-11-23"}, headers=auth_headers), week, "middle", "last"
    )
    assert got == expected  # 23 Nov .. today


def test_history_filters_by_status(frozen_now, client, auth_headers, week):
    response = client.get(DOSES, params={"from": "2026-11-01", "status": "missed"}, headers=auth_headers)
    got, expected = ids(response, week, "too_old", "middle")
    assert got == expected


def test_history_rejects_unknown_status(frozen_now, client, auth_headers):
    response = client.get(DOSES, params={"status": "forgotten"}, headers=auth_headers)
    assert response.status_code == 422
    assert response.json()["code"] == "VALIDATION_ERROR"


def test_history_rejects_bad_dates(frozen_now, client, auth_headers):
    response = client.get(DOSES, params={"from": "26-11-2026"}, headers=auth_headers)
    assert response.status_code == 422


@pytest.mark.parametrize("path", ["", "/adherence"])
def test_range_limits(frozen_now, client, auth_headers, path):
    start = date(2026, 1, 1)
    longest = {"from": str(start), "to": str(start + timedelta(days=91))}  # 92 days
    too_long = {"from": str(start), "to": str(start + timedelta(days=92))}
    backwards = {"from": "2026-11-20", "to": "2026-11-19"}

    assert client.get(f"{DOSES}{path}", params=longest, headers=auth_headers).status_code == 200
    response = client.get(f"{DOSES}{path}", params=too_long, headers=auth_headers)
    assert response.status_code == 400
    assert response.json()["code"] == "RANGE_TOO_LONG"
    response = client.get(f"{DOSES}{path}", params=backwards, headers=auth_headers)
    assert response.status_code == 400
    assert response.json()["code"] == "INVALID_RANGE"


def test_single_day_range_is_allowed(frozen_now, client, auth_headers, week):
    params = {"from": "2026-11-23", "to": "2026-11-23"}
    got, expected = ids(client.get(DOSES, params=params, headers=auth_headers), week, "middle")
    assert got == expected


# ---------------------------------------------------------------- adherence


def test_adherence_defaults_to_the_last_seven_days(frozen_now, client, auth_headers, schedule, week):
    response = client.get(f"{DOSES}/adherence", headers=auth_headers)

    assert response.status_code == 200, response.text
    assert response.json() == {
        "start_day": "2026-11-20",
        "end_day": "2026-11-26",
        "taken": 1,
        "late": 0,
        "missed": 1,
        "skipped": 0,
        "pending": 1,
        "total": 2,
        "adherence_percent": 50.0,
        "on_time_percent": 50.0,
        "by_medicine": [
            {
                "medicine_id": str(schedule.medicine_id),
                "medicine_name": "Panadol",
                "taken": 1,
                "late": 0,
                "missed": 1,
                "skipped": 0,
                "pending": 1,
                "total": 2,
                "adherence_percent": 50.0,
                "on_time_percent": 50.0,
            }
        ],
    }


def test_adherence_without_closed_doses_is_null(frozen_now, client, auth_headers):
    response = client.get(f"{DOSES}/adherence", params={"from": "2026-11-01"}, headers=auth_headers)
    assert response.status_code == 200
    body = response.json()
    assert (body["start_day"], body["end_day"], body["total"]) == ("2026-11-01", "2026-11-26", 0)
    assert body["adherence_percent"] is None
    assert body["on_time_percent"] is None
    assert body["by_medicine"] == []
