"""Daily and weekly reports and streaks (plan T2-1), checked against a week worked out by hand.

The clock is frozen on Thursday 26 Nov 2026, 12:00 in Cairo (UTC+2). The patient takes Panadol at
08:00 and 20:00 Cairo time:

    Sat 21  taken, skipped      broken
    Sun 22  taken, taken        kept
    Mon 23  taken, taken        kept     <- ISO week 2026-W48 starts
    Tue 24  taken, late         kept
    Wed 25  missed, taken       broken
    Thu 26  taken, pending      open (today)
    Fri 27 .. Sun 29            no doses yet

W48 so far: taken 5, late 1, missed 1, pending 1 -> total 7, adherence 6/7 = 85.7 %, on time 71.4 %.
W47 (16-22 Nov): taken 3, skipped 1 -> 75.0 %.
"""

from datetime import UTC, datetime, time, timedelta
from zoneinfo import ZoneInfo

import pytest

from app.models import User
from app.services import report_service
from tests.conftest import PASSWORD, make_user
from tests.factories import make_dose_log, make_link, make_slot_schedule

REPORTS = "/api/v1/reports"
STREAK = "/api/v1/doses/streak"
CAIRO = ZoneInfo("Africa/Cairo")

WEEK = {
    "2026-11-21": ("taken", "skipped"),
    "2026-11-22": ("taken", "taken"),
    "2026-11-23": ("taken", "taken"),
    "2026-11-24": ("taken", "late"),
    "2026-11-25": ("missed", "taken"),
    "2026-11-26": ("taken", "pending"),
}


def cairo(day: str, hour: int) -> datetime:
    return datetime.combine(datetime.fromisoformat(day).date(), time(hour), CAIRO).astimezone(UTC)


def give_doses(db, schedule, plan: dict[str, tuple[str, str]]) -> None:
    for day, (morning, evening) in plan.items():
        make_dose_log(db, schedule, cairo(day, 8), morning)
        make_dose_log(db, schedule, cairo(day, 20), evening)


@pytest.fixture
def patient(db, user) -> User:
    user.timezone = "Africa/Cairo"
    db.commit()
    return user


@pytest.fixture
def schedule(db, patient):
    return make_slot_schedule(db, patient)


@pytest.fixture
def week(db, schedule):
    give_doses(db, schedule, WEEK)


def counts(taken=0, late=0, missed=0, skipped=0, pending=0) -> dict:
    total = taken + late + missed + skipped
    return {
        "taken": taken,
        "late": late,
        "missed": missed,
        "skipped": skipped,
        "pending": pending,
        "total": total,
        "adherence_percent": None if total == 0 else round((taken + late) / total * 100, 1),
        "on_time_percent": None if total == 0 else round(taken / total * 100, 1),
    }


def day(date: str, is_final: bool, perfect: bool, **numbers) -> dict:
    return {"day": date, **counts(**numbers), "is_final": is_final, "perfect": perfect}


# ---------------------------------------------------------------- daily


def test_daily_report_for_a_finished_day(frozen_now, client, auth_headers, schedule, week):
    response = client.get(f"{REPORTS}/daily", params={"date": "2026-11-25"}, headers=auth_headers)

    assert response.status_code == 200, response.text
    assert response.json() == {
        **day("2026-11-25", is_final=True, perfect=False, taken=1, missed=1),
        "by_medicine": [
            {
                "medicine_id": str(schedule.medicine_id),
                "medicine_name": "Panadol",
                **counts(taken=1, missed=1),
            }
        ],
    }


def test_daily_report_defaults_to_today_which_is_not_final(frozen_now, client, auth_headers, week):
    body = client.get(f"{REPORTS}/daily", headers=auth_headers).json()

    assert body["day"] == "2026-11-26"
    assert body["is_final"] is False
    assert body["perfect"] is False
    assert (body["taken"], body["pending"], body["adherence_percent"]) == (1, 1, 100.0)


def test_daily_report_for_a_day_without_doses(frozen_now, client, auth_headers, week):
    body = client.get(f"{REPORTS}/daily", params={"date": "2026-11-27"}, headers=auth_headers).json()
    assert body == {**day("2026-11-27", is_final=False, perfect=False), "by_medicine": []}


def test_days_follow_the_patients_timezone_not_utc(frozen_now, db, client, auth_headers, schedule):
    # 23:30 UTC on the 24th is 01:30 on the 25th in Cairo.
    make_dose_log(db, schedule, datetime(2026, 11, 24, 23, 30, tzinfo=UTC), "taken")

    by_day = {
        d["day"]: d["taken"]
        for d in client.get(
            REPORTS, params={"from": "2026-11-24", "to": "2026-11-25"}, headers=auth_headers
        ).json()
    }
    assert by_day == {"2026-11-24": 0, "2026-11-25": 1}


# ---------------------------------------------------------------- day by day


def test_day_by_day_lists_every_day_of_the_range(frozen_now, client, auth_headers, week):
    response = client.get(REPORTS, params={"from": "2026-11-23", "to": "2026-11-27"}, headers=auth_headers)

    assert response.status_code == 200, response.text
    assert response.json() == [
        day("2026-11-23", is_final=True, perfect=True, taken=2),
        day("2026-11-24", is_final=True, perfect=True, taken=1, late=1),
        day("2026-11-25", is_final=True, perfect=False, taken=1, missed=1),
        day("2026-11-26", is_final=False, perfect=False, taken=1, pending=1),
        day("2026-11-27", is_final=False, perfect=False),
    ]


def test_day_by_day_defaults_to_the_last_seven_days(frozen_now, client, auth_headers, week):
    days = [d["day"] for d in client.get(REPORTS, headers=auth_headers).json()]
    assert days == [f"2026-11-{n}" for n in range(20, 27)]


def test_day_by_day_range_limits(frozen_now, client, auth_headers):
    response = client.get(REPORTS, params={"from": "2026-01-01", "to": "2026-04-03"}, headers=auth_headers)
    assert response.json()["code"] == "RANGE_TOO_LONG"


# ---------------------------------------------------------------- weekly


def test_weekly_report_matches_the_hand_checked_week(frozen_now, client, auth_headers, schedule, week):
    response = client.get(f"{REPORTS}/weekly", params={"week": "2026-W48"}, headers=auth_headers)

    assert response.status_code == 200, response.text
    body = response.json()
    assert {k: body[k] for k in counts()} == counts(taken=5, late=1, missed=1, pending=1)
    assert body["adherence_percent"] == 85.7
    assert body["on_time_percent"] == 71.4
    assert body["week"] == "2026-W48"
    assert (body["start_day"], body["end_day"]) == ("2026-11-23", "2026-11-29")
    assert body["perfect_days"] == 2
    assert body["previous_week_adherence_percent"] == 75.0
    assert [d["day"] for d in body["days"]] == [f"2026-11-{n}" for n in range(23, 30)]
    assert body["days"][2] == day("2026-11-25", is_final=True, perfect=False, taken=1, missed=1)
    assert body["by_medicine"] == [
        {
            "medicine_id": str(schedule.medicine_id),
            "medicine_name": "Panadol",
            **counts(taken=5, late=1, missed=1, pending=1),
        }
    ]


def test_weekly_report_defaults_to_the_current_week(frozen_now, client, auth_headers, week):
    body = client.get(f"{REPORTS}/weekly", headers=auth_headers).json()
    assert body["week"] == "2026-W48"


def test_week_with_no_doses_before_it(frozen_now, client, auth_headers, week):
    body = client.get(f"{REPORTS}/weekly", params={"week": "2026-W47"}, headers=auth_headers).json()
    assert body["adherence_percent"] == 75.0
    assert body["previous_week_adherence_percent"] is None


@pytest.mark.parametrize(
    ("week", "status", "code"),
    [("2026-W54", 400, "INVALID_WEEK"), ("2026-W00", 400, "INVALID_WEEK"), ("2026-48", 422, None)],
)
def test_bad_week(client, auth_headers, week, status, code):
    response = client.get(f"{REPORTS}/weekly", params={"week": week}, headers=auth_headers)
    assert response.status_code == status
    if code:
        assert response.json()["code"] == code


# ---------------------------------------------------------------- streak


def test_streak_is_zero_after_a_missed_dose(frozen_now, client, auth_headers, week):
    response = client.get(STREAK, headers=auth_headers)

    assert response.status_code == 200, response.text
    assert response.json() == {
        "current_days": 0,
        "since": None,
        "best_days": 3,  # Sun 22 to Tue 24
        "last_missed_day": "2026-11-25",
        "today_done": False,
    }


def test_streak_counts_kept_days_and_skips_today_and_empty_days(
    frozen_now, db, client, auth_headers, schedule
):
    give_doses(
        db,
        schedule,
        {
            "2026-11-19": ("missed", "taken"),
            # 20 Nov: no doses (a weekly medicine, say): neither counts nor breaks
            "2026-11-21": ("taken", "taken"),
            "2026-11-22": ("taken", "late"),
            "2026-11-25": ("taken", "taken"),
            "2026-11-26": ("taken", "pending"),  # today, not finished: doesn't count yet
        },
    )

    assert client.get(STREAK, headers=auth_headers).json() == {
        "current_days": 3,
        "since": "2026-11-21",
        "best_days": 3,
        "last_missed_day": "2026-11-19",
        "today_done": False,
    }


def test_today_counts_once_every_dose_is_taken(frozen_now, db, client, auth_headers, schedule):
    give_doses(db, schedule, {"2026-11-25": ("taken", "taken")})
    make_dose_log(db, schedule, cairo("2026-11-26", 8), "taken")

    body = client.get(STREAK, headers=auth_headers).json()
    assert (body["current_days"], body["since"], body["today_done"]) == (2, "2026-11-25", True)
    assert body["last_missed_day"] is None


def test_no_doses_no_streak(frozen_now, client, auth_headers):
    assert client.get(STREAK, headers=auth_headers).json() == {
        "current_days": 0,
        "since": None,
        "best_days": 0,
        "last_missed_day": None,
        "today_done": False,
    }


def test_streak_looks_back_one_year(frozen_now, db, patient, schedule):
    first = datetime(2026, 11, 26).date() - timedelta(days=report_service.STREAK_LOOKBACK_DAYS - 1)
    make_dose_log(db, schedule, cairo(str(first - timedelta(days=1)), 8), "missed")  # too old to see
    make_dose_log(db, schedule, cairo(str(first), 8), "taken")

    result = report_service.streak(db, patient)
    assert (result["current_days"], result["since"], result["last_missed_day"]) == (1, first, None)


def test_other_patients_doses_are_not_counted(frozen_now, db, client, auth_headers, week):
    other = make_user(db, email="other@example.com", timezone="Africa/Cairo")
    give_doses(db, make_slot_schedule(db, other, serial="MC-OTHER-01"), {"2026-11-23": ("missed", "missed")})

    body = client.get(f"{REPORTS}/daily", params={"date": "2026-11-23"}, headers=auth_headers).json()
    assert (body["taken"], body["missed"]) == (2, 0)


# ---------------------------------------------------------------- caregivers


@pytest.fixture
def carer_headers(db, client) -> dict:
    make_user(db, email="carer@example.com", role=2)
    token = client.post("/api/v1/auth/login", json={"email": "carer@example.com", "password": PASSWORD})
    return {"Authorization": f"Bearer {token.json()['access_token']}"}


def carer_paths(patient) -> list[tuple[str, dict]]:
    base = f"/api/v1/caregivers/patients/{patient.id}"
    return [
        (f"{base}/reports/daily", {"date": "2026-11-25"}),
        (f"{base}/reports/weekly", {"week": "2026-W48"}),
        (f"{base}/reports", {"from": "2026-11-23", "to": "2026-11-26"}),
        (f"{base}/streak", {}),
    ]


def test_a_linked_caregiver_sees_the_same_reports(
    frozen_now, db, client, auth_headers, carer_headers, patient, week
):
    carer = db.query(User).filter_by(email="carer@example.com").one()
    make_link(db, patient, carer)
    own = [
        client.get(f"{REPORTS}/daily", params={"date": "2026-11-25"}, headers=auth_headers).json(),
        client.get(f"{REPORTS}/weekly", params={"week": "2026-W48"}, headers=auth_headers).json(),
        client.get(REPORTS, params={"from": "2026-11-23", "to": "2026-11-26"}, headers=auth_headers).json(),
        client.get(STREAK, headers=auth_headers).json(),
    ]

    seen = [client.get(path, params=params, headers=carer_headers) for path, params in carer_paths(patient)]

    assert [r.status_code for r in seen] == [200] * 4
    assert [r.json() for r in seen] == own


def test_caregiver_defaults_use_the_patients_today(frozen_now, db, client, carer_headers, patient, week):
    carer = db.query(User).filter_by(email="carer@example.com").one()
    carer.timezone = "Pacific/Kiritimati"  # already Friday there
    db.commit()
    make_link(db, patient, carer)
    base = f"/api/v1/caregivers/patients/{patient.id}"

    assert client.get(f"{base}/reports/daily", headers=carer_headers).json()["day"] == "2026-11-26"
    assert client.get(f"{base}/reports/weekly", headers=carer_headers).json()["week"] == "2026-W48"
    assert len(client.get(f"{base}/reports", headers=carer_headers).json()) == 7


def test_an_unlinked_caregiver_sees_nothing(frozen_now, client, carer_headers, patient, week):
    for path, params in carer_paths(patient):
        response = client.get(path, params=params, headers=carer_headers)
        assert response.status_code == 404, path
        assert response.json()["code"] == "PATIENT_NOT_FOUND"
