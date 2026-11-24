import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, date, datetime, timedelta

import pytest
from sqlalchemy import delete, event
from sqlalchemy.orm import Session

from app.exceptions import Conflict, NotFound
from app.models import DoseLog, Schedule, User, UserSettings
from app.services import dose_service
from app.services.dose_service import (
    calculate_adherence,
    find_dose_for_removal,
    get_owned_dose,
    list_doses,
    list_today,
    mark_missed_doses,
    mark_taken,
    skip_dose,
    window_for,
    windows_for,
)
from tests.conftest import make_user
from tests.factories import (
    make_dose_log,
    make_medicine,
    make_schedule,
    make_slot_schedule,
    put_in_slot,
    set_missed_after,
)

CAIRO = "Africa/Cairo"
AT = datetime(2026, 11, 26, 8, 0, tzinfo=UTC)


def utc(*args: int) -> datetime:
    return datetime(*args, tzinfo=UTC)


def mins(n: float) -> timedelta:
    return timedelta(minutes=n)


def drop_settings(db: Session, user: User) -> None:
    db.execute(delete(UserSettings).where(UserSettings.user_id == user.id))
    db.commit()
    db.expire(user)


@contextmanager
def count_statements(db: Session) -> Iterator[list[str]]:
    statements: list[str] = []
    connection = db.connection()

    def record(_conn, _cursor, statement, *_args):
        statements.append(statement)

    event.listen(connection, "before_cursor_execute", record)
    try:
        yield statements
    finally:
        event.remove(connection, "before_cursor_execute", record)


@pytest.fixture
def schedule(db: Session, user: User) -> Schedule:
    return make_slot_schedule(db, user)


# ---------------------------------------------------------------- window_for


def test_window_without_neighbours_uses_settings(db, user, schedule):
    dose = make_dose_log(db, schedule, AT)
    window = window_for(db, dose)
    assert (window.start, window.on_time_until, window.end) == (AT - mins(60), AT + mins(30), AT + mins(60))

    set_missed_after(db, user, 120)
    assert window_for(db, dose).end == AT + mins(120)


def test_window_is_capped_by_neighbours_of_the_same_schedule_any_status(db, user, schedule):
    set_missed_after(db, user, 240)
    make_dose_log(db, schedule, AT - mins(80), status="taken")
    dose = make_dose_log(db, schedule, AT)
    make_dose_log(db, schedule, AT + mins(100), status="skipped")
    # a dose of another schedule close by doesn't matter
    other = make_slot_schedule(db, user, serial="MC-DOSE-0002", name="Other")
    make_dose_log(db, other, AT + mins(10))

    window = window_for(db, dose)

    assert window.start == AT - mins(40)
    assert window.end == AT + mins(50)


def test_window_without_settings_row_uses_60(db, user, schedule):
    drop_settings(db, user)
    dose = make_dose_log(db, schedule, AT)
    assert window_for(db, dose).end == AT + mins(60)


def test_windows_for_nothing_runs_no_query(db):
    with count_statements(db) as statements:
        assert windows_for(db, []) == {}
    assert statements == []


def test_window_sees_unflushed_neighbours(db, schedule):
    dose = make_dose_log(db, schedule, AT)
    db.add(DoseLog(schedule_id=schedule.id, scheduled_at=AT + mins(40), status="pending"))
    assert window_for(db, dose).end == AT + mins(20)


# ---------------------------------------------------------------- mark_taken


@pytest.mark.parametrize(
    ("offset", "status"),
    [(-60, "taken"), (0, "taken"), (30, "taken"), (31, "late"), (60, "late")],
)
def test_mark_taken_classifies_inside_the_window(db, schedule, offset, status):
    dose = make_dose_log(db, schedule, AT)

    result = mark_taken(db, dose, taken_at=AT + mins(offset), source="device")

    assert result is dose
    assert (dose.status, dose.taken_at, dose.source) == (status, AT + mins(offset), "device")
    assert schedule.slot.pills_remaining == 29


@pytest.mark.parametrize("offset", [-61, 60.01, 120])
def test_mark_taken_outside_the_window_is_rejected(db, schedule, offset):
    dose = make_dose_log(db, schedule, AT)

    with pytest.raises(Conflict) as exc_info:
        mark_taken(db, dose, taken_at=AT + mins(offset), source="app")

    assert exc_info.value.code == "DOSE_WINDOW_CLOSED"
    assert (dose.status, dose.taken_at, dose.source) == ("pending", None, None)
    db.refresh(schedule.slot)
    assert schedule.slot.pills_remaining == 30


def test_mark_taken_corrects_a_missed_dose_inside_its_window(db, schedule):
    dose = make_dose_log(db, schedule, AT, status="missed", source="auto")
    mark_taken(db, dose, taken_at=AT + mins(45), source="device")
    assert (dose.status, dose.source) == ("late", "device")


def test_mark_taken_missed_dose_outside_its_window_stays_missed(db, schedule):
    dose = make_dose_log(db, schedule, AT, status="missed", source="auto")
    with pytest.raises(Conflict) as exc_info:
        mark_taken(db, dose, taken_at=AT + mins(61), source="device")
    assert exc_info.value.code == "DOSE_WINDOW_CLOSED"
    assert dose.status == "missed"


@pytest.mark.parametrize("status", ["taken", "late", "skipped"])
def test_mark_taken_twice_is_rejected(db, schedule, status):
    dose = make_dose_log(db, schedule, AT, status=status)
    with pytest.raises(Conflict) as exc_info:
        mark_taken(db, dose, taken_at=AT, source="app")
    assert exc_info.value.code == "DOSE_ALREADY_RECORDED"


def test_mark_taken_double_take_does_not_decrement_twice(db, schedule):
    dose = make_dose_log(db, schedule, AT)
    mark_taken(db, dose, taken_at=AT, source="device")
    with pytest.raises(Conflict):
        mark_taken(db, dose, taken_at=AT + mins(1), source="app")
    assert schedule.slot.pills_remaining == 29


def test_mark_taken_uses_pills_per_dose_and_never_goes_below_zero(db, user):
    schedule = make_slot_schedule(db, user, pills_per_dose=2, pills_in_slot=3)
    first = make_dose_log(db, schedule, AT)
    second = make_dose_log(db, schedule, AT + mins(240))

    mark_taken(db, first, taken_at=AT, source="device")
    assert schedule.slot.pills_remaining == 1
    mark_taken(db, second, taken_at=AT + mins(240), source="device")
    assert schedule.slot.pills_remaining == 0


def test_mark_taken_does_not_touch_a_slot_that_holds_another_medicine(db, user, schedule):
    other = make_medicine(db, user, name="Refilled with something else")
    put_in_slot(db, schedule.slot, other, pills=12)
    dose = make_dose_log(db, schedule, AT)

    mark_taken(db, dose, taken_at=AT, source="app")

    assert dose.status == "taken"
    assert schedule.slot.pills_remaining == 12


def test_mark_taken_with_an_emptied_slot(db, schedule):
    schedule.slot.medicine_id = None
    db.commit()
    dose = make_dose_log(db, schedule, AT)
    mark_taken(db, dose, taken_at=AT, source="app")
    assert dose.status == "taken"
    assert schedule.slot.pills_remaining == 30


# ---------------------------------------------------------------- skip_dose


def test_skip_pending_dose(db, schedule):
    dose = make_dose_log(db, schedule, AT)
    assert skip_dose(db, dose) is dose
    assert (dose.status, dose.source, dose.taken_at) == ("skipped", "app", None)
    assert schedule.slot.pills_remaining == 30


@pytest.mark.parametrize("status", ["taken", "late", "skipped", "missed"])
def test_skip_recorded_dose_is_rejected(db, schedule, status):
    dose = make_dose_log(db, schedule, AT, status=status)
    with pytest.raises(Conflict) as exc_info:
        skip_dose(db, dose)
    assert exc_info.value.code == "DOSE_ALREADY_RECORDED"
    assert dose.status == status


# ---------------------------------------------------------------- find_dose_for_removal


def test_find_dose_for_removal_picks_the_window_that_contains_the_moment(db, schedule):
    morning = make_dose_log(db, schedule, AT)
    later = make_dose_log(db, schedule, AT + mins(120))
    slot_id = schedule.slot_id

    assert find_dose_for_removal(db, slot_id, AT + mins(50)) is morning
    assert find_dose_for_removal(db, slot_id, AT + mins(70)) is later
    # AT+60 is the end of the first window and the start of the second: tie -> earlier dose
    assert find_dose_for_removal(db, slot_id, AT + mins(60)) is morning
    assert find_dose_for_removal(db, slot_id, AT - mins(60)) is morning


def test_find_dose_for_removal_prefers_the_nearest_dose(db, user, schedule):
    second = make_schedule(db, schedule.medicine, schedule.slot, times=["08:20"])
    make_dose_log(db, schedule, AT)
    near = make_dose_log(db, second, AT + mins(20))

    assert find_dose_for_removal(db, schedule.slot_id, AT + mins(15)) is near


def test_find_dose_for_removal_returns_none_outside_every_window(db, schedule):
    make_dose_log(db, schedule, AT)
    assert find_dose_for_removal(db, schedule.slot_id, AT + mins(61)) is None
    assert find_dose_for_removal(db, schedule.slot_id, AT - mins(61)) is None
    assert find_dose_for_removal(db, schedule.slot_id, AT + mins(600)) is None


def test_find_dose_for_removal_ignores_recorded_doses_but_matches_missed(db, schedule):
    dose = make_dose_log(db, schedule, AT, status="taken")
    assert find_dose_for_removal(db, schedule.slot_id, AT + mins(10)) is None
    dose.status = "skipped"
    db.commit()
    assert find_dose_for_removal(db, schedule.slot_id, AT + mins(10)) is None
    dose.status = "missed"
    db.commit()
    assert find_dose_for_removal(db, schedule.slot_id, AT + mins(10)) is dose


def test_find_dose_for_removal_ignores_other_slots(db, user, schedule):
    other = make_slot_schedule(db, user, serial="MC-DOSE-0002", name="Other")
    make_dose_log(db, other, AT)
    assert find_dose_for_removal(db, schedule.slot_id, AT) is None
    assert find_dose_for_removal(db, other.slot_id, AT) is not None


# ---------------------------------------------------------------- mark_missed_doses


def statuses(db: Session, *doses: DoseLog) -> list[tuple[str, str | None]]:
    for dose in doses:
        db.refresh(dose)
    return [(dose.status, dose.source) for dose in doses]


def test_mark_missed_at_window_end_boundary(db, schedule):
    dose = make_dose_log(db, schedule, AT)

    assert mark_missed_doses(db, now=AT + mins(60)) == []  # exactly window_end: still takeable
    missed = mark_missed_doses(db, now=AT + mins(60) + timedelta(seconds=1))

    assert [d.id for d in missed] == [dose.id]
    assert statuses(db, dose) == [("missed", "auto")]
    assert mark_missed_doses(db, now=AT + mins(120)) == []


def test_mark_missed_returns_doses_with_relations_loaded(db, schedule):
    make_dose_log(db, schedule, AT + mins(5))
    make_dose_log(db, schedule, AT - mins(600))
    missed = mark_missed_doses(db, now=AT + mins(200))

    assert [d.scheduled_at for d in missed] == [AT - mins(600), AT + mins(5)]
    with count_statements(db) as statements:
        assert {(d.schedule.medicine.name, d.schedule.slot.slot_number, d.status) for d in missed} == {
            ("Panadol", 1, "missed")
        }
    assert statements == []


def test_mark_missed_uses_each_patients_setting(db, user, schedule):
    set_missed_after(db, user, 120)
    other_user = make_user(db, email="other@example.com")
    other = make_slot_schedule(db, other_user, serial="MC-DOSE-0002")
    mine = make_dose_log(db, schedule, AT)
    theirs = make_dose_log(db, other, AT)

    assert [d.id for d in mark_missed_doses(db, now=AT + mins(61))] == [theirs.id]
    assert mark_missed_doses(db, now=AT + mins(120)) == []
    assert [d.id for d in mark_missed_doses(db, now=AT + mins(121))] == [mine.id]


def test_mark_missed_without_settings_row_uses_60(db, user, schedule):
    drop_settings(db, user)
    dose = make_dose_log(db, schedule, AT)
    assert mark_missed_doses(db, now=AT + mins(59)) == []
    assert [d.id for d in mark_missed_doses(db, now=AT + mins(61))] == [dose.id]


@pytest.mark.parametrize("next_status", ["pending", "taken"])
def test_mark_missed_caps_by_half_the_gap_to_the_next_dose(db, user, schedule, next_status):
    set_missed_after(db, user, 240)
    dose = make_dose_log(db, schedule, AT)
    following = make_dose_log(db, schedule, AT + mins(120), status=next_status)

    assert mark_missed_doses(db, now=AT + mins(60)) == []
    assert [d.id for d in mark_missed_doses(db, now=AT + mins(61))] == [dose.id]
    assert statuses(db, following) == [(next_status, None)]


def test_mark_missed_leaves_future_and_recorded_doses_alone(db, schedule):
    taken = make_dose_log(db, schedule, AT - mins(300), status="taken", source="device")
    skipped = make_dose_log(db, schedule, AT - mins(200), status="skipped", source="app")
    open_window = make_dose_log(db, schedule, AT)
    future = make_dose_log(db, schedule, AT + mins(240))

    assert mark_missed_doses(db, now=AT + mins(30)) == []
    assert statuses(db, taken, skipped, open_window, future) == [
        ("taken", "device"),
        ("skipped", "app"),
        ("pending", None),
        ("pending", None),
    ]


def test_mark_missed_defaults_to_now(frozen_now, db, schedule):
    dose = make_dose_log(db, schedule, frozen_now - mins(61))
    make_dose_log(db, schedule, frozen_now - mins(10))
    assert [d.id for d in mark_missed_doses(db)] == [dose.id]


def test_mark_missed_rejects_naive_now(db):
    with pytest.raises(ValueError):
        mark_missed_doses(db, now=datetime(2026, 11, 26, 10, 0))


def test_mark_missed_refreshes_already_loaded_doses(db, schedule):
    dose = make_dose_log(db, schedule, AT)
    (missed,) = mark_missed_doses(db, now=AT + mins(90))
    assert missed is dose
    assert (dose.status, dose.source) == ("missed", "auto")


# ---------------------------------------------------------------- get_owned_dose


def test_get_owned_dose(db, user, schedule):
    dose = make_dose_log(db, schedule, AT)
    assert get_owned_dose(db, user, dose.id) is dose


def test_get_owned_dose_of_another_user_is_not_found(db, user, schedule):
    dose = make_dose_log(db, schedule, AT)
    stranger = make_user(db, email="stranger@example.com")
    with pytest.raises(NotFound) as exc_info:
        get_owned_dose(db, stranger, dose.id)
    assert exc_info.value.code == "DOSE_NOT_FOUND"


def test_get_unknown_dose_is_not_found(db, user):
    with pytest.raises(NotFound) as exc_info:
        get_owned_dose(db, user, uuid.uuid4())
    assert exc_info.value.code == "DOSE_NOT_FOUND"


# ---------------------------------------------------------------- listing


@pytest.fixture
def cairo_user(db: Session) -> User:
    return make_user(db, email="cairo@example.com", timezone=CAIRO)


@pytest.fixture
def cairo_day(db: Session, cairo_user: User) -> dict[str, DoseLog]:
    """Doses around local 26 Nov in Cairo (UTC+2): [25T22:00Z, 26T22:00Z)."""
    schedule = make_slot_schedule(db, cairo_user, serial="MC-CAIRO-01")
    return {
        "before": make_dose_log(db, schedule, utc(2026, 11, 25, 21, 59)),
        "midnight": make_dose_log(db, schedule, utc(2026, 11, 25, 22, 0), status="taken"),
        "noon": make_dose_log(db, schedule, utc(2026, 11, 26, 10, 0)),
        "last": make_dose_log(db, schedule, utc(2026, 11, 26, 21, 59), status="skipped"),
        "next_day": make_dose_log(db, schedule, utc(2026, 11, 26, 22, 0)),
    }


def test_list_today_follows_the_local_day(db, cairo_user, cairo_day):
    today = list_today(db, cairo_user.id, CAIRO, now=utc(2026, 11, 25, 22, 30))  # 00:30 local, 26 Nov
    assert [d.id for d in today] == [cairo_day[k].id for k in ("midnight", "noon", "last")]


def test_list_today_defaults_to_now(frozen_now, db, cairo_user, cairo_day):
    assert [d.id for d in list_today(db, cairo_user.id, CAIRO)] == [
        cairo_day[k].id for k in ("midnight", "noon", "last")
    ]


def test_list_doses_across_local_midnight(db, cairo_user, cairo_day):
    stranger = make_user(db, email="stranger@example.com")
    make_dose_log(db, make_slot_schedule(db, stranger, serial="MC-OTHER-01"), utc(2026, 11, 26, 9, 0))

    found = list_doses(db, cairo_user.id, start=utc(2026, 11, 25, 21, 0), end=utc(2026, 11, 26, 22, 0))

    assert [d.id for d in found] == [cairo_day[k].id for k in ("before", "midnight", "noon", "last")]


def test_list_doses_filters_by_status(db, cairo_user, cairo_day):
    found = list_doses(db, cairo_user.id, start=utc(2026, 11, 25), end=utc(2026, 11, 28), status="pending")
    assert [d.id for d in found] == [cairo_day[k].id for k in ("before", "noon", "next_day")]


def test_list_doses_and_windows_take_two_queries(db, cairo_user, cairo_day):
    patient_id = cairo_user.id
    db.expire_all()
    with count_statements(db) as statements:
        found = list_doses(db, patient_id, start=utc(2026, 11, 25), end=utc(2026, 11, 28))
        windows = dose_service.windows_for(db, found)
        rows = [(d.schedule.medicine.name, d.schedule.slot.slot_number, windows[d.id].end) for d in found]
    assert len(statements) == 2
    assert len(rows) == 5
    # neighbours come from the whole schedule: 25T21:59 and 25T22:00 are a minute apart
    assert windows[cairo_day["before"].id].end == utc(2026, 11, 25, 21, 59, 30)


# ---------------------------------------------------------------- adherence


def test_adherence_counts_and_percentages(db, cairo_user):
    a = make_slot_schedule(db, cairo_user, serial="MC-ADH-01", name="Aspirin")
    b = make_slot_schedule(db, cairo_user, serial="MC-ADH-02", name="Bisoprolol")
    # local days 24..25 Nov in Cairo = [23T22:00Z, 25T22:00Z)
    make_dose_log(db, a, utc(2026, 11, 23, 22, 0), status="taken")
    make_dose_log(db, a, utc(2026, 11, 24, 8, 0), status="late")
    make_dose_log(db, a, utc(2026, 11, 24, 20, 0), status="missed")
    make_dose_log(db, a, utc(2026, 11, 25, 21, 59), status="pending")
    make_dose_log(db, b, utc(2026, 11, 24, 8, 0), status="skipped")
    make_dose_log(db, b, utc(2026, 11, 25, 8, 0), status="taken")
    # outside the range
    make_dose_log(db, a, utc(2026, 11, 23, 21, 59), status="missed")
    make_dose_log(db, b, utc(2026, 11, 25, 22, 0), status="missed")
    # another patient
    stranger = make_user(db, email="stranger@example.com")
    make_dose_log(db, make_slot_schedule(db, stranger, serial="MC-ADH-03"), utc(2026, 11, 24, 8), "missed")

    with count_statements(db) as statements:
        result = calculate_adherence(
            db, cairo_user.id, start_day=date(2026, 11, 24), end_day=date(2026, 11, 25), tz_name=CAIRO
        )

    assert len(statements) == 1
    assert result == {
        "start_day": date(2026, 11, 24),
        "end_day": date(2026, 11, 25),
        "taken": 2,
        "late": 1,
        "missed": 1,
        "skipped": 1,
        "pending": 1,
        "total": 5,
        "adherence_percent": 60.0,
        "on_time_percent": 40.0,
        "by_medicine": [
            {
                "medicine_id": a.medicine_id,
                "medicine_name": "Aspirin",
                "taken": 1,
                "late": 1,
                "missed": 1,
                "skipped": 0,
                "pending": 1,
                "total": 3,
                "adherence_percent": 66.7,
                "on_time_percent": 33.3,
            },
            {
                "medicine_id": b.medicine_id,
                "medicine_name": "Bisoprolol",
                "taken": 1,
                "late": 0,
                "missed": 0,
                "skipped": 1,
                "pending": 0,
                "total": 2,
                "adherence_percent": 50.0,
                "on_time_percent": 50.0,
            },
        ],
    }


def test_adherence_with_only_pending_doses_is_none_not_zero(db, cairo_user):
    schedule = make_slot_schedule(db, cairo_user, serial="MC-ADH-01")
    make_dose_log(db, schedule, utc(2026, 11, 24, 8, 0))

    result = calculate_adherence(
        db, cairo_user.id, start_day=date(2026, 11, 24), end_day=date(2026, 11, 24), tz_name=CAIRO
    )

    assert (result["total"], result["pending"]) == (0, 1)
    assert result["adherence_percent"] is None
    assert result["on_time_percent"] is None
    assert result["by_medicine"][0]["adherence_percent"] is None


def test_adherence_with_no_doses(db, cairo_user):
    result = calculate_adherence(
        db, cairo_user.id, start_day=date(2026, 11, 24), end_day=date(2026, 11, 30), tz_name=CAIRO
    )
    assert result["total"] == 0
    assert result["adherence_percent"] is None
    assert result["by_medicine"] == []
