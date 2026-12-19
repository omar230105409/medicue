"""Adherence reports for the signed-in patient (plan T2-1). Caregiver versions are in caregivers.py."""

from datetime import date

from fastapi import APIRouter, Depends, Query
from sqlalchemy.orm import Session

from app.core import timeutil
from app.core.deps import get_current_user
from app.database import get_db
from app.exceptions import BadRequest
from app.models import User
from app.routers.doses import FromDay, ToDay, _day_range
from app.schemas.report import DailyReportOut, DayReportOut, WeeklyReportOut
from app.services import report_service

router = APIRouter(prefix="/reports", tags=["reports"])

ReportDay = Query(None, alias="date", description="Local day (YYYY-MM-DD). Default: today.")
ReportWeek = Query(
    None, pattern=r"^\d{4}-W\d{2}$", description="ISO week, e.g. 2026-W48. Default: the current week."
)


def week_monday(patient: User, week: str | None) -> date:
    """Monday of an ISO week like 2026-W48, or of the patient's current local week."""
    if week is None:
        today = timeutil.local_today(patient.timezone)
        return date.fromordinal(today.toordinal() - today.weekday())
    year, number = week.split("-W")
    try:
        return date.fromisocalendar(int(year), int(number), 1)
    except ValueError:
        raise BadRequest(f"{week} is not a week of {year}.", code="INVALID_WEEK") from None


def day_or_today(patient: User, day: date | None) -> date:
    return timeutil.local_today(patient.timezone) if day is None else day


@router.get("/daily", response_model=DailyReportOut)
def daily(
    day: date | None = ReportDay, user: User = Depends(get_current_user), db: Session = Depends(get_db)
):
    """One local day: counts, whether it is final, and each medicine."""
    return report_service.daily_report(db, user, day_or_today(user, day))


@router.get("/weekly", response_model=WeeklyReportOut)
def weekly(
    week: str | None = ReportWeek, user: User = Depends(get_current_user), db: Session = Depends(get_db)
):
    """An ISO week (Monday to Sunday): totals, each day, each medicine, and last week's adherence."""
    return report_service.weekly_report(db, user, week_monday(user, week))


@router.get("", response_model=list[DayReportOut])
def day_by_day(
    start_day: date | None = FromDay,
    end_day: date | None = ToDay,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    """One report per local day `from`..`to` (default: the last 7 days; at most 92), for charts."""
    start_day, end_day = _day_range(user, start_day, end_day)
    return report_service.day_reports(db, user, start_day=start_day, end_day=end_day)
