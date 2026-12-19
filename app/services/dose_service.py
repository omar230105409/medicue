"""Dose actions, the missed-dose sweep, listings and adherence (plan D1, 6.4, 6.5, 6.7).

Nothing here commits: functions may flush, the caller (request handler or job) commits.
A dose belongs to `dose.schedule.medicine.user_id`; that user's timezone and `user_settings`
(`missed_after_min`, 60 when the row is missing) decide its window.

Listings and adherence are keyed by patient id + timezone so caregiver views can reuse them.
"""

import uuid
from collections.abc import Iterable
from datetime import date, datetime, timedelta

from sqlalchemy import Select, func, select, text
from sqlalchemy.orm import Session, aliased, contains_eager, selectinload

from app.core import timeutil
from app.exceptions import BadRequest, Conflict, NotFound
from app.models import Device, DoseLog, Medicine, Schedule, Slot, User, UserSettings
from app.services import notification_service
from app.services.dose_window import DoseWindow, classify_take, compute_window

DEFAULT_MISSED_AFTER_MIN = 60
OPEN_STATUSES = ("pending", "missed")  # a missed dose can still be corrected inside its window
REMOVAL_LOOKAROUND = timedelta(minutes=300)  # no window is wider than 60 min early / 240 min late


# ---------------------------------------------------------------- windows


def _window_query() -> Select:
    """DoseLog + the inputs of its window: previous/next scheduled_at of the same schedule (any
    status) and the owner's missed_after_min. Neighbours are correlated index lookups on
    idx_dose_logs_history, so the cost is per selected row, not per schedule history."""
    other = aliased(DoseLog)
    previous_at = (
        select(func.max(other.scheduled_at))
        .where(other.schedule_id == DoseLog.schedule_id, other.scheduled_at < DoseLog.scheduled_at)
        .correlate(DoseLog)
        .scalar_subquery()
    )
    next_at = (
        select(func.min(other.scheduled_at))
        .where(other.schedule_id == DoseLog.schedule_id, other.scheduled_at > DoseLog.scheduled_at)
        .correlate(DoseLog)
        .scalar_subquery()
    )
    return (
        select(
            DoseLog,
            previous_at,
            next_at,
            func.coalesce(UserSettings.missed_after_min, DEFAULT_MISSED_AFTER_MIN),
        )
        .join(Schedule, Schedule.id == DoseLog.schedule_id)
        .join(Medicine, Medicine.id == Schedule.medicine_id)
        .outerjoin(UserSettings, UserSettings.user_id == Medicine.user_id)
    )


def _doses_with_windows(db: Session, query: Select) -> list[tuple[DoseLog, DoseWindow]]:
    db.flush()  # the app's sessions don't autoflush; make unflushed neighbours visible
    return [
        (dose, compute_window(dose.scheduled_at, missed_after, previous_at, next_at))
        for dose, previous_at, next_at, missed_after in db.execute(query)
    ]


def windows_for(db: Session, doses: Iterable[DoseLog]) -> dict[uuid.UUID, DoseWindow]:
    """Windows of many doses in one query (no N+1), keyed by dose id."""
    ids = {dose.id for dose in doses}
    if not ids:
        return {}
    rows = _doses_with_windows(db, _window_query().where(DoseLog.id.in_(ids)))
    return {dose.id: window for dose, window in rows}


def window_for(db: Session, dose: DoseLog) -> DoseWindow:
    return windows_for(db, [dose])[dose.id]


# ---------------------------------------------------------------- actions


def _lock(db: Session, dose: DoseLog) -> None:
    """Re-read the dose under a row lock so the bottle and the app can't both record it."""
    db.flush()
    db.refresh(dose, with_for_update=True)


def mark_taken(
    db: Session,
    dose: DoseLog,
    *,
    taken_at: datetime,
    source: str,
    verified_by: str | None = None,
    confidence: float | None = None,
    needs_confirmation: bool = False,
    count_pills: bool = True,
) -> DoseLog:
    """Record a take (plan 6.4 step 2 / 6.5). 'taken' up to +30 min, then 'late' up to window_end.

    A 'missed' dose is corrected when the take falls inside its window (late offline sync).
    `verified_by` defaults to `source` (the lid/drawer rule or the app). With `count_pills`, the dose's
    pills leave the slot while it still holds this schedule's medicine; the camera passes False and sets
    the real count itself.
    """
    _lock(db, dose)
    if dose.status not in OPEN_STATUSES:
        raise Conflict("This dose is already recorded.", code="DOSE_ALREADY_RECORDED")
    status = classify_take(window_for(db, dose), taken_at)
    if status is None:
        raise Conflict(
            "This dose can no longer be recorded: its window has closed.", code="DOSE_WINDOW_CLOSED"
        )
    dose.status = status
    dose.taken_at = taken_at
    dose.source = source
    dose.verified_by = verified_by or source
    dose.confidence = confidence
    dose.needs_confirmation = needs_confirmation

    schedule = dose.schedule
    slot = schedule.slot
    if count_pills and slot.medicine_id == schedule.medicine_id:
        _change_pills(db, slot, -schedule.medicine.pills_amount_taken)
    db.flush()
    return dose


def _change_pills(db: Session, slot: Slot, delta: int) -> None:
    """Add `delta` pills to the slot (never below 0), then check low supply."""
    # Computed in SQL so two takes from the same slot can't overwrite each other.
    slot.pills_remaining = func.greatest(Slot.pills_remaining + delta, 0)
    db.flush()
    notification_service.notify_low_supply(db, slot)  # reloads pills_remaining after the flush


def skip_dose(db: Session, dose: DoseLog) -> DoseLog:
    """The patient chose not to take a pending dose."""
    _lock(db, dose)
    if dose.status != "pending":
        raise Conflict("This dose is already recorded.", code="DOSE_ALREADY_RECORDED")
    dose.status = "skipped"
    dose.source = "app"
    db.flush()
    return dose


MAX_SNOOZES = 3
APP_CLOCK_SKEW = timedelta(minutes=5)
OFFLINE_TAKE_MAX_AGE = timedelta(days=7)


def snooze_dose(db: Session, dose: DoseLog, *, minutes: int, now: datetime | None = None) -> DoseLog:
    """The patient snoozed the reminder in the app: remind again after `minutes` (never past the window).

    Only for a pending dose whose window has started; at most MAX_SNOOZES times. The window itself
    doesn't move, so a snoozed dose is still missed when the window closes.
    """
    now = timeutil.utcnow() if now is None else now
    _lock(db, dose)
    if dose.status != "pending":
        raise Conflict("This dose is already recorded.", code="DOSE_ALREADY_RECORDED")
    window = window_for(db, dose)
    if now < window.start:
        raise Conflict("This dose isn't due yet.", code="DOSE_NOT_DUE")
    if now > window.end:
        raise Conflict("This dose can no longer be taken: its window has closed.", code="DOSE_WINDOW_CLOSED")
    if dose.snooze_count >= MAX_SNOOZES:
        raise Conflict(f"A dose can be snoozed at most {MAX_SNOOZES} times.", code="SNOOZE_LIMIT")
    dose.snoozed_until = min(now + timedelta(minutes=minutes), window.end)
    dose.snooze_count += 1
    db.flush()
    return dose


def app_taken_at(taken_at: datetime | None, now: datetime | None = None) -> datetime:
    """When the patient tapped "taken": now, or the time the app recorded while offline."""
    now = timeutil.utcnow() if now is None else now
    if taken_at is None:
        return now
    if taken_at > now + APP_CLOCK_SKEW:
        raise BadRequest("taken_at is in the future. Check the phone's clock.", code="TAKEN_AT_IN_FUTURE")
    if taken_at < now - OFFLINE_TAKE_MAX_AGE:
        raise BadRequest("taken_at is more than 7 days ago.", code="TAKEN_AT_TOO_OLD")
    return min(taken_at, now)


def already_applied(db: Session, dose: DoseLog, client_event_id: uuid.UUID | None) -> bool:
    """True when the app is retrying an action this dose already got (same client_event_id): answer with
    the dose as it is instead of applying it twice. An id already used on another dose is refused."""
    if client_event_id is None:
        return False
    if dose.client_event_id == client_event_id:
        return True
    if db.scalar(select(DoseLog.id).where(DoseLog.client_event_id == client_event_id)) is not None:
        raise Conflict("This client_event_id was already used for another dose.", code="CLIENT_EVENT_REUSED")
    return False


def confirm_dose(db: Session, dose: DoseLog, *, taken: bool, now: datetime | None = None) -> DoseLog:
    """The patient answers "Did you take it?" for a take the bottle wasn't sure about.

    taken=True keeps the take and clears the flag. taken=False undoes it: the dose is pending again while
    its window is open, otherwise missed. Pills the drawer/lid rule subtracted go back into the slot; a
    camera count stays (the camera saw the pills leave).
    """
    now = timeutil.utcnow() if now is None else now
    _lock(db, dose)
    if not dose.needs_confirmation:
        raise Conflict("This dose doesn't need confirming.", code="DOSE_CONFIRMATION_NOT_NEEDED")
    dose.needs_confirmation = False
    notification_service.mark_key_read(db, f"dose_unconfirmed:{dose.id}")
    if taken:
        dose.verified_by = dose.verified_by or "app"
        db.flush()
        return dose

    schedule = dose.schedule
    slot = schedule.slot
    if dose.verified_by != "camera" and slot.medicine_id == schedule.medicine_id:
        _change_pills(db, slot, schedule.medicine.pills_amount_taken)
    window_open = now <= window_for(db, dose).end
    dose.taken_at = None
    dose.confidence = None
    if window_open:
        dose.status, dose.source, dose.verified_by = "pending", None, None
    else:
        dose.status, dose.source, dose.verified_by = "missed", "app", "app"
    db.flush()
    if not window_open:
        notification_service.notify_dose_missed(db, [dose])
    return dose


def find_dose_for_removal(
    db: Session, slot_id: uuid.UUID, at: datetime, *, any_status: bool = False
) -> DoseLog | None:
    """The open ('pending' or 'missed') dose of a schedule on `slot_id` whose window contains `at`
    (with `any_status`, also one that is already recorded).

    Nearest scheduled_at wins; on a tie the earlier dose. Used by the bottle event matcher.
    Only active schedules of the bottle's CURRENT owner, for the medicine now in the slot, count,
    so after a bottle changes hands an opening can never confirm the previous patient's dose.
    """
    query = (
        _window_query()
        .join(Slot, Slot.id == Schedule.slot_id)
        .join(Device, Device.id == Slot.device_id)
        .where(
            Schedule.slot_id == slot_id,
            Schedule.is_active.is_(True),
            Schedule.medicine_id == Slot.medicine_id,
            Medicine.user_id == Device.owner_id,
            DoseLog.scheduled_at.between(at - REMOVAL_LOOKAROUND, at + REMOVAL_LOOKAROUND),
        )
    )
    if not any_status:
        query = query.where(DoseLog.status.in_(OPEN_STATUSES))
    matches = [dose for dose, window in _doses_with_windows(db, query) if window.contains(at)]
    if not matches:
        return None
    return min(matches, key=lambda dose: (abs(dose.scheduled_at - at), dose.scheduled_at))


# ---------------------------------------------------------------- missed-dose sweep

# One statement. `due` uses the partial index idx_dose_logs_due (status = 'pending'). LEAD runs
# over every dose (any status) of the due schedules from their oldest due dose onward, which is
# all it needs to see the next dose. LEAST ignores the NULL half-gap of a schedule's last dose.
# Only rows that are really closing are locked, with SKIP LOCKED so a concurrent sweep or a
# bottle event holding the row is not waited for (that dose is handled by the next run).
_MARK_MISSED_SQL = text(
    """
    WITH due AS (
        SELECT id, schedule_id, scheduled_at
        FROM dose_logs
        WHERE status = 'pending' AND scheduled_at < :now
    ),
    since AS (
        SELECT schedule_id, min(scheduled_at) AS first_due
        FROM due
        GROUP BY schedule_id
    ),
    neighbours AS (
        SELECT d.id,
               lead(d.scheduled_at) OVER (PARTITION BY d.schedule_id ORDER BY d.scheduled_at) AS next_at
        FROM dose_logs d
        JOIN since s ON s.schedule_id = d.schedule_id AND d.scheduled_at >= s.first_due
    ),
    closed AS (
        SELECT due.id
        FROM due
        JOIN neighbours n ON n.id = due.id
        JOIN schedules sc ON sc.id = due.schedule_id
        JOIN medicines m ON m.id = sc.medicine_id
        JOIN users u ON u.id = m.user_id
        LEFT JOIN user_settings us ON us.user_id = u.id
        WHERE due.scheduled_at + LEAST(
                  make_interval(mins => COALESCE(us.missed_after_min, :default_missed_after)),
                  (n.next_at - due.scheduled_at) / 2
              ) < :now
    ),
    locked AS (
        SELECT d.id
        FROM dose_logs d
        JOIN closed c ON c.id = d.id
        WHERE d.status = 'pending'
        FOR UPDATE OF d SKIP LOCKED
    )
    UPDATE dose_logs
    SET status = 'missed', source = 'auto'
    FROM locked
    WHERE dose_logs.id = locked.id
    RETURNING dose_logs.id
    """
)


def mark_missed_doses(db: Session, now: datetime | None = None) -> list[DoseLog]:
    """Every pending dose whose window_end < now becomes 'missed' (source 'auto').

    Returns the updated doses with schedule, medicine and slot loaded (for notifications),
    ordered by scheduled_at. A second call with the same `now` returns [].
    """
    now = timeutil.utcnow() if now is None else now
    if now.tzinfo is None:
        raise ValueError("now must be timezone-aware")
    db.flush()
    ids = db.scalars(_MARK_MISSED_SQL, {"now": now, "default_missed_after": DEFAULT_MISSED_AFTER_MIN}).all()
    if not ids:
        return []
    return list(
        db.scalars(
            select(DoseLog)
            .where(DoseLog.id.in_(ids))
            .options(
                selectinload(DoseLog.schedule).selectinload(Schedule.medicine),
                selectinload(DoseLog.schedule).selectinload(Schedule.slot),
            )
            .order_by(DoseLog.scheduled_at, DoseLog.id)
            .execution_options(populate_existing=True)
        )
    )


# ---------------------------------------------------------------- reading


def get_owned_dose(db: Session, user: User, dose_id: uuid.UUID) -> DoseLog:
    dose = db.get(DoseLog, dose_id)
    if dose is None or dose.schedule.medicine.user_id != user.id:
        raise NotFound("Dose not found.", code="DOSE_NOT_FOUND")
    return dose


def list_doses(
    db: Session, patient_id: uuid.UUID, *, start: datetime, end: datetime, status: str | None = None
) -> list[DoseLog]:
    """The patient's doses scheduled in [start, end), oldest first, schedule/medicine/slot loaded."""
    db.flush()
    query = (
        select(DoseLog)
        .join(DoseLog.schedule)
        .join(Schedule.medicine)
        .join(Schedule.slot)
        .options(
            contains_eager(DoseLog.schedule).contains_eager(Schedule.medicine),
            contains_eager(DoseLog.schedule).contains_eager(Schedule.slot),
        )
        .where(Medicine.user_id == patient_id, DoseLog.scheduled_at >= start, DoseLog.scheduled_at < end)
        .order_by(DoseLog.scheduled_at, DoseLog.id)
    )
    if status is not None:
        query = query.where(DoseLog.status == status)
    return list(db.scalars(query))


def list_today(
    db: Session, patient_id: uuid.UUID, tz_name: str, now: datetime | None = None
) -> list[DoseLog]:
    """The patient's doses of their local calendar day."""
    start, end = timeutil.local_day_bounds_utc(timeutil.local_today(tz_name, now), tz_name)
    return list_doses(db, patient_id, start=start, end=end)


# ---------------------------------------------------------------- adherence

COUNTED = ("taken", "late", "missed", "skipped", "pending")


def _percent(part: int, whole: int) -> float | None:
    return None if whole == 0 else round(part / whole * 100, 1)


def summarize(counts: dict[str, int]) -> dict:
    total = counts["taken"] + counts["late"] + counts["missed"] + counts["skipped"]
    return {
        **counts,
        "total": total,
        "adherence_percent": _percent(counts["taken"] + counts["late"], total),
        "on_time_percent": _percent(counts["taken"], total),
    }


def calculate_adherence(
    db: Session, patient_id: uuid.UUID, *, start_day: date, end_day: date, tz_name: str
) -> dict:
    """Plan 6.7 over local days start_day..end_day (inclusive), overall and per medicine.

    adherence % = (taken + late) / (taken + late + missed + skipped); on_time % = taken / same.
    `total` is that denominator (pending is reported but not counted); no closed dose -> None.
    """
    start = timeutil.local_day_bounds_utc(start_day, tz_name)[0]
    end = timeutil.local_day_bounds_utc(end_day, tz_name)[1]
    db.flush()
    rows = db.execute(
        select(
            Medicine.id,
            Medicine.name,
            *(func.count().filter(DoseLog.status == status) for status in COUNTED),
        )
        .select_from(DoseLog)
        .join(Schedule, Schedule.id == DoseLog.schedule_id)
        .join(Medicine, Medicine.id == Schedule.medicine_id)
        .where(Medicine.user_id == patient_id, DoseLog.scheduled_at >= start, DoseLog.scheduled_at < end)
        .group_by(Medicine.id, Medicine.name)
        .order_by(Medicine.name, Medicine.id)
    ).all()

    overall = dict.fromkeys(COUNTED, 0)
    by_medicine = []
    for medicine_id, medicine_name, *numbers in rows:
        counts = dict(zip(COUNTED, numbers, strict=True))
        for status, number in counts.items():
            overall[status] += number
        by_medicine.append({"medicine_id": medicine_id, "medicine_name": medicine_name, **summarize(counts)})
    return {"start_day": start_day, "end_day": end_day, **summarize(overall), "by_medicine": by_medicine}
