"""Pending dose generation (plan sections 6.1-6.3, job `generate_pending_doses` in D2).

Nothing here commits: functions may flush, the caller (request handler or job) commits.
Every write is idempotent (INSERT ... ON CONFLICT DO NOTHING), so running a job twice is harmless.
"""

import logging
import uuid
from collections.abc import Iterable
from datetime import date, datetime, timedelta

from sqlalchemy import delete, select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.orm import Session, contains_eager

from app.core import timeutil
from app.models import DoseLog, Medicine, Schedule

logger = logging.getLogger(__name__)

# Rows per INSERT statement; keeps us far below PostgreSQL's 65 535 bind-parameter limit.
_INSERT_BATCH = 5000


def _resolve_now(now: datetime | None) -> datetime:
    if now is None:
        return timeutil.utcnow()
    if now.tzinfo is None:
        raise ValueError("now must be timezone-aware")
    return now


def is_due_on(schedule: Schedule, day: date) -> bool:
    """Plan 6.1: does `schedule` run on local calendar day `day`?"""
    if not schedule.is_active or day < schedule.start_date:
        return False
    if schedule.end_date is not None and day > schedule.end_date:
        return False
    if day.isoweekday() not in schedule.days_of_week:
        return False
    return (day - schedule.start_date).days % schedule.every_n_days == 0


def dose_times_for_date(schedule: Schedule, day: date, tz_name: str) -> list[datetime]:
    """Sorted, de-duplicated UTC dose instants of `schedule` on local day `day` ([] if not due)."""
    if not is_due_on(schedule, day):
        return []
    return sorted({timeutil.local_to_utc(day, hhmm, tz_name) for hhmm in schedule.times})


def generate_pending_doses(
    db: Session,
    *,
    now: datetime | None = None,
    schedule_ids: Iterable[uuid.UUID] | None = None,
    user_id: uuid.UUID | None = None,
    days_ahead: int = 1,
) -> int:
    """Insert pending dose_logs for local today .. today+days_ahead of each patient.

    Only active schedules of active (not archived) medicines, only dose times strictly after `now`
    (a past dose would instantly become missed and alert caregivers). Returns rows inserted.
    """
    now = _resolve_now(now)
    db.flush()  # make unflushed schedule edits visible to the query below

    query = (
        select(Schedule)
        .join(Schedule.medicine)
        .join(Medicine.user)
        .options(contains_eager(Schedule.medicine).contains_eager(Medicine.user))
        .where(Schedule.is_active.is_(True), Medicine.is_active.is_(True))
    )
    if schedule_ids is not None:
        ids = list(schedule_ids)
        if not ids:
            return 0
        query = query.where(Schedule.id.in_(ids))
    if user_id is not None:
        query = query.where(Medicine.user_id == user_id)

    rows: list[dict] = []
    for schedule in db.scalars(query).unique():
        tz_name = schedule.medicine.user.timezone
        today = timeutil.local_today(tz_name, now)
        for offset in range(days_ahead + 1):
            day = today + timedelta(days=offset)
            try:
                instants = dose_times_for_date(schedule, day, tz_name)
            except ValueError:
                logger.warning("schedule %s has invalid times %r; skipped", schedule.id, schedule.times)
                break
            rows.extend(
                {"schedule_id": schedule.id, "scheduled_at": at, "status": "pending"}
                for at in instants
                if at > now
            )

    inserted = 0
    for start in range(0, len(rows), _INSERT_BATCH):
        stmt = (
            pg_insert(DoseLog)
            .values(rows[start : start + _INSERT_BATCH])
            .on_conflict_do_nothing(index_elements=[DoseLog.schedule_id, DoseLog.scheduled_at])
            .returning(DoseLog.id)
        )
        inserted += len(db.execute(stmt).all())
    return inserted


def delete_future_pending(db: Session, schedule_ids: Iterable[uuid.UUID], now: datetime) -> int:
    """Delete `pending` doses after `now` of these schedules. History and past rows are kept."""
    ids = list(schedule_ids)
    if not ids:
        return 0
    now = _resolve_now(now)
    db.flush()
    result = db.execute(
        delete(DoseLog)
        .where(DoseLog.schedule_id.in_(ids), DoseLog.status == "pending", DoseLog.scheduled_at > now)
        .execution_options(synchronize_session="fetch")
    )
    return result.rowcount


def regenerate_schedules(db: Session, schedule_ids: Iterable[uuid.UUID], now: datetime | None = None) -> int:
    """After a schedule is created/edited/archived: replace its future pending doses. Returns inserted."""
    ids = list(schedule_ids)
    now = _resolve_now(now)
    delete_future_pending(db, ids, now)
    return generate_pending_doses(db, now=now, schedule_ids=ids)


def regenerate_for_user(db: Session, user_id: uuid.UUID, now: datetime | None = None) -> int:
    """After a timezone change (or similar): regenerate all of the user's schedules. Returns inserted."""
    now = _resolve_now(now)
    db.flush()
    ids = db.scalars(select(Schedule.id).join(Schedule.medicine).where(Medicine.user_id == user_id)).all()
    delete_future_pending(db, ids, now)
    return generate_pending_doses(db, now=now, user_id=user_id)
