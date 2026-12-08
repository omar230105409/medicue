"""Daily and weekly adherence reports and streaks (plan T2-1), computed from dose_logs on request.

Nothing is stored, so a report always matches the dose history, late bottle syncs and corrections
included. Days are the patient's local calendar days; counts follow plan 6.7
(dose_service.summarize: pending is shown but not counted).

Streak rule: a day *keeps* the streak when it has at least one taken/late dose, no missed or
skipped dose and nothing pending. A missed or skipped dose *breaks* it. A day with no doses, or
with doses still pending (today, usually), does neither, so weekly medicines and an unfinished
today don't reset anyone's streak.
"""

import uuid
from datetime import date, datetime, timedelta

from sqlalchemy import func, select, text
from sqlalchemy.orm import Session

from app.core import timeutil
from app.models import DoseLog, Medicine, Schedule, User
from app.services import dose_service
from app.services.dose_service import COUNTED, summarize

STREAK_LOOKBACK_DAYS = 365


def _empty() -> dict[str, int]:
    return dict.fromkeys(COUNTED, 0)


def daily_counts(
    db: Session, patient_id: uuid.UUID, *, start_day: date, end_day: date, tz_name: str
) -> dict[date, dict[str, int]]:
    """Dose counts per local day start_day..end_day (inclusive); days without doses are left out."""
    start = timeutil.local_day_bounds_utc(start_day, tz_name)[0]
    end = timeutil.local_day_bounds_utc(end_day, tz_name)[1]
    db.flush()
    local_day = func.date(func.timezone(tz_name, DoseLog.scheduled_at))
    rows = db.execute(
        select(local_day, *(func.count().filter(DoseLog.status == status) for status in COUNTED))
        .select_from(DoseLog)
        .join(Schedule, Schedule.id == DoseLog.schedule_id)
        .join(Medicine, Medicine.id == Schedule.medicine_id)
        .where(Medicine.user_id == patient_id, DoseLog.scheduled_at >= start, DoseLog.scheduled_at < end)
        .group_by(text("1"))  # the local day; GROUP BY 1 so the timezone parameter isn't bound twice
    ).all()
    return {day: dict(zip(COUNTED, numbers, strict=True)) for day, *numbers in rows}


def _kind(counts: dict[str, int]) -> str:
    if counts["missed"] or counts["skipped"]:
        return "broken"
    if counts["pending"]:
        return "open"
    if counts["taken"] or counts["late"]:
        return "kept"
    return "none"


def _day(day: date, counts: dict[str, int], today: date) -> dict:
    return {
        "day": day,
        **summarize(counts),
        "is_final": day < today and counts["pending"] == 0,
        "perfect": _kind(counts) == "kept",
    }


def _days(start_day: date, end_day: date) -> list[date]:
    return [start_day + timedelta(days=n) for n in range((end_day - start_day).days + 1)]


def day_reports(
    db: Session, patient: User, *, start_day: date, end_day: date, now: datetime | None = None
) -> list[dict]:
    """One report per local day of the range, days without doses included (all zeros)."""
    today = timeutil.local_today(patient.timezone, now)
    counts = daily_counts(db, patient.id, start_day=start_day, end_day=end_day, tz_name=patient.timezone)
    return [_day(day, counts.get(day, _empty()), today) for day in _days(start_day, end_day)]


def daily_report(db: Session, patient: User, day: date, now: datetime | None = None) -> dict:
    """One local day: the counts, whether the day is over, and the per-medicine split."""
    (report,) = day_reports(db, patient, start_day=day, end_day=day, now=now)
    adherence = dose_service.calculate_adherence(
        db, patient.id, start_day=day, end_day=day, tz_name=patient.timezone
    )
    return {**report, "by_medicine": adherence["by_medicine"]}


def weekly_report(db: Session, patient: User, monday: date, now: datetime | None = None) -> dict:
    """The ISO week starting on `monday`: totals, each day, each medicine, and last week's adherence."""
    sunday = monday + timedelta(days=6)
    year, week, _ = monday.isocalendar()
    days = day_reports(db, patient, start_day=monday, end_day=sunday, now=now)
    totals = dose_service.calculate_adherence(
        db, patient.id, start_day=monday, end_day=sunday, tz_name=patient.timezone
    )
    previous = dose_service.calculate_adherence(
        db,
        patient.id,
        start_day=monday - timedelta(days=7),
        end_day=monday - timedelta(days=1),
        tz_name=patient.timezone,
    )
    return {
        **totals,
        "week": f"{year}-W{week:02d}",
        "perfect_days": sum(day["perfect"] for day in days),
        "previous_week_adherence_percent": previous["adherence_percent"],
        "days": days,
    }


def streak(db: Session, patient: User, now: datetime | None = None) -> dict:
    """Current and best streak of days with every dose taken, over the last 365 local days."""
    today = timeutil.local_today(patient.timezone, now)
    first = today - timedelta(days=STREAK_LOOKBACK_DAYS - 1)
    counts = daily_counts(db, patient.id, start_day=first, end_day=today, tz_name=patient.timezone)
    kinds = {day: _kind(c) for day, c in counts.items()}

    best = run = 0
    for day in _days(first, today):
        kind = kinds.get(day, "none")
        if kind == "broken":
            run = 0
        elif kind == "kept":
            run += 1
            best = max(best, run)

    current, since, last_missed = 0, None, None
    for day in reversed(_days(first, today)):
        kind = kinds.get(day, "none")
        if kind == "broken":
            last_missed = day
            break
        if kind == "kept":
            current, since = current + 1, day

    return {
        "current_days": current,
        "since": since,
        "best_days": best,
        "last_missed_day": last_missed,
        "today_done": kinds.get(today) == "kept",
    }
