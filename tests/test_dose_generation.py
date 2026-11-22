import uuid
from collections.abc import Callable
from datetime import UTC, date, datetime, timedelta

import pytest
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.core import timeutil
from app.models import DoseLog, Schedule, User
from app.services import dose_generation
from app.services.dose_generation import (
    delete_future_pending,
    dose_times_for_date,
    generate_pending_doses,
    is_due_on,
    regenerate_for_user,
    regenerate_schedules,
)
from tests.conftest import make_user
from tests.factories import make_device, make_dose_log, make_medicine, make_schedule, put_in_slot

CAIRO = "Africa/Cairo"
NOW = datetime(2026, 11, 26, 10, 0, tzinfo=UTC)  # Thursday; 12:00 in Cairo


def utc(*args: int) -> datetime:
    return datetime(*args, tzinfo=UTC)


# ---------------------------------------------------------------- helpers


def new_schedule(
    db: Session,
    owner: User,
    serial: str = "MC-DOSE-0001",
    medicine_active: bool = True,
    **schedule_kwargs,
) -> Schedule:
    """A device + medicine in slot 1 + schedule for `owner`. Serial must be unique per call."""
    device = make_device(db, owner=owner, serial=serial, slots=1)
    medicine = make_medicine(db, owner, name=f"Med {serial}", is_active=medicine_active)
    slot = put_in_slot(db, device.slots[0], medicine)
    return make_schedule(db, medicine, slot, **schedule_kwargs)


def doses(db: Session, schedule: Schedule) -> list[tuple[datetime, str]]:
    rows = db.execute(
        select(DoseLog.scheduled_at, DoseLog.status)
        .where(DoseLog.schedule_id == schedule.id)
        .order_by(DoseLog.scheduled_at)
    ).all()
    return [(at, status) for at, status in rows]


def pending_times(db: Session, schedule: Schedule) -> list[datetime]:
    return [at for at, status in doses(db, schedule) if status == "pending"]


def count_doses(db: Session) -> int:
    return db.scalar(select(func.count()).select_from(DoseLog))


@pytest.fixture
def cairo_user(db: Session) -> User:
    return make_user(db, email="cairo@example.com", timezone=CAIRO)


@pytest.fixture
def forbid_commit(db: Session, monkeypatch: pytest.MonkeyPatch) -> Callable[[], None]:
    """Call it after the setup: from then on a db.commit() fails the test (callers own the transaction)."""

    def fail() -> None:
        raise AssertionError("dose_generation must not commit")

    return lambda: monkeypatch.setattr(db, "commit", fail)


# ---------------------------------------------------------------- is_due_on

MON, TUE, WED, THU, FRI, SAT, SUN = (date(2026, 11, d) for d in range(23, 30))  # 23 Nov 2026 is a Monday


def plain_schedule(**kwargs) -> Schedule:
    values = {
        "times": ["08:00"],
        "days_of_week": [1, 2, 3, 4, 5, 6, 7],
        "start_date": MON,
        "end_date": None,
        "every_n_days": 1,
        "is_active": True,
    }
    values.update(kwargs)
    return Schedule(**values)


@pytest.mark.parametrize(
    ("kwargs", "day", "expected"),
    [
        ({}, MON, True),
        ({}, SUN, True),
        ({"is_active": False}, WED, False),
        # weekdays
        ({"days_of_week": [1, 3, 5]}, MON, True),
        ({"days_of_week": [1, 3, 5]}, TUE, False),
        ({"days_of_week": [1, 3, 5]}, FRI, True),
        ({"days_of_week": [6, 7]}, SAT, True),
        ({"days_of_week": [6, 7]}, THU, False),
        ({"days_of_week": []}, MON, False),
        # start / end are inclusive
        ({"start_date": WED}, TUE, False),
        ({"start_date": WED}, WED, True),
        ({"end_date": WED}, WED, True),
        ({"end_date": WED}, THU, False),
        ({"start_date": WED, "end_date": WED}, WED, True),
        # every n days, counted from start_date
        ({"every_n_days": 2}, MON, True),
        ({"every_n_days": 2}, TUE, False),
        ({"every_n_days": 2}, WED, True),
        ({"every_n_days": 3}, TUE, False),
        ({"every_n_days": 3}, WED, False),
        ({"every_n_days": 3}, THU, True),
        ({"every_n_days": 3}, SUN, True),
        ({"every_n_days": 3, "start_date": TUE}, FRI, True),
        # weekday filter and interval combine
        ({"every_n_days": 2, "days_of_week": [1, 2, 4]}, WED, False),
        ({"every_n_days": 2, "days_of_week": [1, 2, 4]}, MON, True),
    ],
)
def test_is_due_on(kwargs: dict, day: date, expected: bool) -> None:
    assert is_due_on(plain_schedule(**kwargs), day) is expected


# ---------------------------------------------------------------- dose_times_for_date


@pytest.mark.parametrize(
    ("times", "day", "tz", "expected"),
    [
        (
            ["20:00", "08:00", "08:00", "13:30"],
            THU,
            CAIRO,
            [utc(2026, 11, 26, 6), utc(2026, 11, 26, 11, 30), utc(2026, 11, 26, 18)],
        ),
        (["08:00"], THU, "UTC", [utc(2026, 11, 26, 8)]),
        # both times fall on the same instant once the DST gap is resolved -> one entry
        (["01:00", "00:30"], date(2026, 4, 24), CAIRO, [utc(2026, 4, 23, 22)]),
        # overlap -> first occurrence only
        (["23:30"], date(2026, 10, 29), CAIRO, [utc(2026, 10, 29, 20, 30)]),
    ],
)
def test_dose_times_for_date(times: list[str], day: date, tz: str, expected: list[datetime]) -> None:
    schedule = plain_schedule(times=times, start_date=date(2026, 1, 1))
    assert dose_times_for_date(schedule, day, tz) == expected


def test_dose_times_for_date_not_due_is_empty() -> None:
    schedule = plain_schedule(times=["08:00", "20:00"], days_of_week=[1])
    assert dose_times_for_date(schedule, TUE, CAIRO) == []


# ---------------------------------------------------------------- generate_pending_doses


def test_generate_creates_future_doses_for_today_and_tomorrow(
    db: Session, cairo_user: User, forbid_commit: Callable[[], None]
) -> None:
    schedule = new_schedule(db, cairo_user, times=["08:00", "20:00"])
    forbid_commit()

    inserted = generate_pending_doses(db, now=NOW)

    # today 08:00 Cairo = 06:00Z is already past -> skipped
    assert inserted == 3
    assert doses(db, schedule) == [
        (utc(2026, 11, 26, 18), "pending"),
        (utc(2026, 11, 27, 6), "pending"),
        (utc(2026, 11, 27, 18), "pending"),
    ]


def test_generate_twice_inserts_nothing_the_second_time(db: Session, cairo_user: User) -> None:
    new_schedule(db, cairo_user, times=["08:00", "20:00"])
    assert generate_pending_doses(db, now=NOW) == 3
    assert generate_pending_doses(db, now=NOW) == 0
    assert count_doses(db) == 3


def test_generate_skips_dose_exactly_at_now(db: Session, cairo_user: User) -> None:
    schedule = new_schedule(db, cairo_user, times=["20:00"])
    assert generate_pending_doses(db, now=utc(2026, 11, 26, 18)) == 1
    assert pending_times(db, schedule) == [utc(2026, 11, 27, 18)]


@pytest.mark.parametrize(("days_ahead", "expected"), [(0, 1), (1, 3), (3, 7)])
def test_generate_days_ahead(db: Session, cairo_user: User, days_ahead: int, expected: int) -> None:
    new_schedule(db, cairo_user, times=["08:00", "20:00"])
    assert generate_pending_doses(db, now=NOW, days_ahead=days_ahead) == expected


@pytest.mark.parametrize(
    ("schedule_kwargs", "medicine_active"),
    [({"is_active": False}, True), ({}, False)],
    ids=["inactive-schedule", "archived-medicine"],
)
def test_generate_ignores_inactive_schedule_and_archived_medicine(
    db: Session, cairo_user: User, schedule_kwargs: dict, medicine_active: bool
) -> None:
    new_schedule(db, cairo_user, medicine_active=medicine_active, times=["20:00"], **schedule_kwargs)
    assert generate_pending_doses(db, now=NOW) == 0
    assert count_doses(db) == 0


def test_generate_respects_schedule_end_date(db: Session, cairo_user: User) -> None:
    schedule = new_schedule(db, cairo_user, times=["20:00"], end_date=date(2026, 11, 26))
    assert generate_pending_doses(db, now=NOW) == 1
    assert pending_times(db, schedule) == [utc(2026, 11, 26, 18)]


def test_generate_filters_by_schedule_ids(db: Session, cairo_user: User) -> None:
    first = new_schedule(db, cairo_user, serial="MC-A", times=["20:00"])
    second = new_schedule(db, cairo_user, serial="MC-B", times=["21:00"])

    assert generate_pending_doses(db, now=NOW, schedule_ids=iter([first.id])) == 2
    assert len(doses(db, first)) == 2
    assert doses(db, second) == []
    assert generate_pending_doses(db, now=NOW, schedule_ids=[]) == 0


def test_generate_filters_by_user_id(db: Session, cairo_user: User) -> None:
    other = make_user(db, email="other@example.com", timezone=CAIRO)
    mine = new_schedule(db, cairo_user, serial="MC-A", times=["20:00"])
    theirs = new_schedule(db, other, serial="MC-B", times=["20:00"])

    assert generate_pending_doses(db, now=NOW, user_id=cairo_user.id) == 2
    assert len(doses(db, mine)) == 2
    assert doses(db, theirs) == []
    # both filters together: a schedule of another user matches nothing
    assert generate_pending_doses(db, now=NOW, schedule_ids=[theirs.id], user_id=cairo_user.id) == 0


def test_generate_uses_each_patients_local_day(db: Session, cairo_user: User) -> None:
    utc_user = make_user(db, email="utc@example.com")
    cairo = new_schedule(db, cairo_user, serial="MC-A", times=["12:00"])
    utc_schedule = new_schedule(db, utc_user, serial="MC-B", times=["12:00"])
    now = utc(2026, 11, 26, 23)  # Cairo: already 27 Nov 01:00; UTC: still 26 Nov

    assert generate_pending_doses(db, now=now) == 3
    assert pending_times(db, cairo) == [utc(2026, 11, 27, 10), utc(2026, 11, 28, 10)]
    assert pending_times(db, utc_schedule) == [utc(2026, 11, 27, 12)]


def test_generate_on_dst_gap_day(db: Session, cairo_user: User) -> None:
    schedule = new_schedule(db, cairo_user, times=["00:30"])
    # 23 Apr 14:00 Cairo: today's 00:30 is past; tomorrow's 00:30 does not exist -> 01:00 local
    assert generate_pending_doses(db, now=utc(2026, 4, 23, 12)) == 1
    assert pending_times(db, schedule) == [utc(2026, 4, 23, 22)]


def test_generate_on_dst_overlap_day(db: Session, cairo_user: User) -> None:
    schedule = new_schedule(db, cairo_user, times=["23:30"])
    assert generate_pending_doses(db, now=utc(2026, 10, 29, 10), days_ahead=0) == 1
    assert pending_times(db, schedule) == [utc(2026, 10, 29, 20, 30)]


def test_generate_skips_schedule_with_invalid_times(
    db: Session, cairo_user: User, caplog: pytest.LogCaptureFixture
) -> None:
    broken = new_schedule(db, cairo_user, serial="MC-A", times=["8am"])
    good = new_schedule(db, cairo_user, serial="MC-B", times=["20:00"])

    assert generate_pending_doses(db, now=NOW) == 2
    assert doses(db, broken) == []
    assert len(doses(db, good)) == 2
    assert "invalid times" in caplog.text


def test_generate_inserts_in_batches(db: Session, cairo_user: User, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(dose_generation, "_INSERT_BATCH", 2)
    new_schedule(db, cairo_user, times=["08:00", "20:00"])
    assert generate_pending_doses(db, now=NOW, days_ahead=2) == 5
    assert count_doses(db) == 5


def test_generate_sees_unflushed_changes(db: Session, cairo_user: User) -> None:
    schedule = new_schedule(db, cairo_user, times=["20:00"])
    schedule.is_active = False  # not committed or flushed
    assert generate_pending_doses(db, now=NOW) == 0


def test_generate_defaults_now_to_utcnow(
    db: Session, cairo_user: User, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(timeutil, "utcnow", lambda: NOW)
    new_schedule(db, cairo_user, times=["08:00", "20:00"])
    assert generate_pending_doses(db) == 3


def test_naive_now_is_rejected(db: Session) -> None:
    with pytest.raises(ValueError, match="timezone-aware"):
        generate_pending_doses(db, now=datetime(2026, 11, 26, 10))
    with pytest.raises(ValueError, match="timezone-aware"):
        delete_future_pending(db, [uuid.uuid4()], datetime(2026, 11, 26))


# ---------------------------------------------------------------- delete_future_pending


def test_delete_future_pending_keeps_history_and_past_rows(
    db: Session, cairo_user: User, forbid_commit: Callable[[], None]
) -> None:
    schedule = new_schedule(db, cairo_user, serial="MC-A")
    other = new_schedule(db, cairo_user, serial="MC-B")
    hour = timedelta(hours=1)
    db.add_all(
        [
            DoseLog(schedule_id=schedule.id, scheduled_at=NOW - hour, status="pending"),  # past pending
            DoseLog(schedule_id=schedule.id, scheduled_at=NOW, status="pending"),  # exactly now
            DoseLog(schedule_id=schedule.id, scheduled_at=NOW + hour, status="pending"),  # deleted
            DoseLog(schedule_id=schedule.id, scheduled_at=NOW + 2 * hour, status="pending"),  # deleted
            DoseLog(schedule_id=schedule.id, scheduled_at=NOW + 3 * hour, status="taken"),
            DoseLog(schedule_id=schedule.id, scheduled_at=NOW + 4 * hour, status="late"),
            DoseLog(schedule_id=schedule.id, scheduled_at=NOW + 5 * hour, status="skipped"),
            DoseLog(schedule_id=schedule.id, scheduled_at=NOW - 2 * hour, status="missed"),
            DoseLog(schedule_id=other.id, scheduled_at=NOW + hour, status="pending"),  # other schedule
        ]
    )
    db.flush()
    forbid_commit()

    assert delete_future_pending(db, [schedule.id], NOW) == 2
    assert doses(db, schedule) == [
        (NOW - 2 * hour, "missed"),
        (NOW - hour, "pending"),
        (NOW, "pending"),
        (NOW + 3 * hour, "taken"),
        (NOW + 4 * hour, "late"),
        (NOW + 5 * hour, "skipped"),
    ]
    assert doses(db, other) == [(NOW + hour, "pending")]


def test_delete_future_pending_with_no_ids(db: Session) -> None:
    assert delete_future_pending(db, [], NOW) == 0


# ---------------------------------------------------------------- regenerate


def test_regenerate_after_changing_times(
    db: Session, cairo_user: User, forbid_commit: Callable[[], None]
) -> None:
    schedule = new_schedule(db, cairo_user, times=["08:00", "20:00"])
    assert generate_pending_doses(db, now=NOW) == 3
    make_dose_log(db, schedule, utc(2026, 11, 26, 6), status="taken", taken_at=utc(2026, 11, 26, 6, 5))
    forbid_commit()
    schedule.times = ["09:00", "21:00"]

    # today 09:00 Cairo (07:00Z) is past; today 21:00 and both tomorrow are new
    assert regenerate_schedules(db, [schedule.id], now=NOW) == 3
    assert doses(db, schedule) == [
        (utc(2026, 11, 26, 6), "taken"),
        (utc(2026, 11, 26, 19), "pending"),
        (utc(2026, 11, 27, 7), "pending"),
        (utc(2026, 11, 27, 19), "pending"),
    ]


def test_regenerate_archived_schedule_removes_future_pending(db: Session, cairo_user: User) -> None:
    schedule = new_schedule(db, cairo_user, times=["20:00"])
    generate_pending_doses(db, now=NOW)
    schedule.is_active = False

    assert regenerate_schedules(db, iter([schedule.id]), now=NOW) == 0
    assert doses(db, schedule) == []


def test_regenerate_schedules_defaults_now(
    db: Session, cairo_user: User, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(timeutil, "utcnow", lambda: NOW)
    schedule = new_schedule(db, cairo_user, times=["20:00"])
    assert regenerate_schedules(db, [schedule.id]) == 2


def test_regenerate_for_user_after_timezone_change(db: Session, forbid_commit: Callable[[], None]) -> None:
    patient = make_user(db, email="mover@example.com")  # UTC
    other = make_user(db, email="stays@example.com")
    first = new_schedule(db, patient, serial="MC-A", times=["20:00"])
    second = new_schedule(db, patient, serial="MC-B", times=["22:00"])
    untouched = new_schedule(db, other, serial="MC-C", times=["20:00"])
    generate_pending_doses(db, now=NOW)
    assert pending_times(db, first) == [utc(2026, 11, 26, 20), utc(2026, 11, 27, 20)]
    forbid_commit()

    patient.timezone = CAIRO
    assert regenerate_for_user(db, patient.id, now=NOW) == 4

    assert pending_times(db, first) == [utc(2026, 11, 26, 18), utc(2026, 11, 27, 18)]
    assert pending_times(db, second) == [utc(2026, 11, 26, 20), utc(2026, 11, 27, 20)]
    assert pending_times(db, untouched) == [utc(2026, 11, 26, 20), utc(2026, 11, 27, 20)]


def test_regenerate_for_user_defaults_now(
    db: Session, cairo_user: User, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(timeutil, "utcnow", lambda: NOW)
    new_schedule(db, cairo_user, times=["08:00", "20:00"])
    assert regenerate_for_user(db, cairo_user.id) == 3


def test_regenerate_for_user_without_schedules(db: Session, cairo_user: User) -> None:
    assert regenerate_for_user(db, cairo_user.id, now=NOW) == 0
