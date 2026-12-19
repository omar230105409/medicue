import uuid
from datetime import date, timedelta

from fastapi import APIRouter, Depends, Query
from sqlalchemy.orm import Session

from app.constants import DoseStatus
from app.core import timeutil
from app.core.deps import get_current_user
from app.database import get_db
from app.exceptions import BadRequest
from app.models import DoseLog, User
from app.schemas.dose import AdherenceOut, DoseActionIn, DoseConfirmIn, DoseOut, DoseSnoozeIn, DoseTakeIn
from app.schemas.report import StreakOut
from app.services import dose_service, report_service

router = APIRouter(prefix="/doses", tags=["doses"])

DEFAULT_DAYS = 7
MAX_RANGE_DAYS = 92

FromDay = Query(None, alias="from", description="First local day (YYYY-MM-DD). Default: 6 days before `to`.")
ToDay = Query(None, alias="to", description="Last local day, inclusive (YYYY-MM-DD). Default: today.")


def _day_range(user: User, start_day: date | None, end_day: date | None) -> tuple[date, date]:
    """Local days of the patient; defaults to the last 7 days through today."""
    if end_day is None:
        end_day = timeutil.local_today(user.timezone)
    if start_day is None:
        start_day = end_day - timedelta(days=DEFAULT_DAYS - 1)
    if end_day < start_day:
        raise BadRequest("`to` must be on or after `from`.", code="INVALID_RANGE")
    if (end_day - start_day).days + 1 > MAX_RANGE_DAYS:
        raise BadRequest(f"Ask for at most {MAX_RANGE_DAYS} days at a time.", code="RANGE_TOO_LONG")
    return start_day, end_day


def _out(db: Session, doses: list[DoseLog]) -> list[DoseOut]:
    windows = dose_service.windows_for(db, doses)
    return [DoseOut.from_dose(dose, windows[dose.id]) for dose in doses]


@router.get("/today", response_model=list[DoseOut])
def list_today(user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    """Today's doses in the patient's timezone, oldest first."""
    return _out(db, dose_service.list_today(db, user.id, user.timezone))


@router.get("/adherence", response_model=AdherenceOut)
def adherence(
    start_day: date | None = FromDay,
    end_day: date | None = ToDay,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    """Adherence over local days `from`..`to` (at most 92 days), overall and per medicine."""
    start_day, end_day = _day_range(user, start_day, end_day)
    return dose_service.calculate_adherence(
        db, user.id, start_day=start_day, end_day=end_day, tz_name=user.timezone
    )


@router.get("/streak", response_model=StreakOut)
def streak(user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    """Days in a row with every dose taken: current and best (last 365 days)."""
    return report_service.streak(db, user)


@router.get("", response_model=list[DoseOut])
def list_doses(
    start_day: date | None = FromDay,
    end_day: date | None = ToDay,
    status: DoseStatus | None = Query(None),
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    """Dose history over local days `from`..`to` (at most 92 days), oldest first."""
    start_day, end_day = _day_range(user, start_day, end_day)
    start = timeutil.local_day_bounds_utc(start_day, user.timezone)[0]
    end = timeutil.local_day_bounds_utc(end_day, user.timezone)[1]
    return _out(db, dose_service.list_doses(db, user.id, start=start, end=end, status=status))


def _applied_once(db: Session, dose: DoseLog, data: DoseActionIn | None, apply) -> DoseLog:
    """Run `apply` unless the app is retrying the same action (same client_event_id)."""
    client_event_id = data.client_event_id if data else None
    if not dose_service.already_applied(db, dose, client_event_id):
        apply()
        if client_event_id is not None:
            dose.client_event_id = client_event_id
    db.commit()
    return dose


@router.post("/{dose_id}/take", response_model=DoseOut)
def take_dose(
    dose_id: uuid.UUID,
    data: DoseTakeIn | None = None,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    """Record the dose as taken from the app: 'taken' up to 30 min after the time, then 'late' until the
    window closes (409 DOSE_WINDOW_CLOSED after that). The body is optional: `taken_at` for a take made
    offline, `client_event_id` so a retry isn't applied twice."""
    dose = dose_service.get_owned_dose(db, user, dose_id)
    taken_at = dose_service.app_taken_at(data.taken_at if data else None)
    _applied_once(db, dose, data, lambda: dose_service.mark_taken(db, dose, taken_at=taken_at, source="app"))
    return _out(db, [dose])[0]


@router.post("/{dose_id}/snooze", response_model=DoseOut)
def snooze_dose(
    dose_id: uuid.UUID,
    data: DoseSnoozeIn | None = None,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    """Snooze the reminder of a due, pending dose (at most 3 times). The bottle won't buzz again before
    snoozed_until; the dose window doesn't move."""
    dose = dose_service.get_owned_dose(db, user, dose_id)
    minutes = (data.minutes if data else None) or (user.settings.snooze_min if user.settings else 10)
    _applied_once(db, dose, data, lambda: dose_service.snooze_dose(db, dose, minutes=minutes))
    return _out(db, [dose])[0]


@router.post(
    "/{dose_id}/confirm",
    response_model=DoseOut,
    responses={409: {"description": "DOSE_CONFIRMATION_NOT_NEEDED: the dose isn't flagged."}},
)
def confirm_dose(
    dose_id: uuid.UUID,
    data: DoseConfirmIn,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    """Answer "Did you take it?" for a dose with needs_confirmation (the camera or the drawer wasn't
    sure). taken=true keeps the take; taken=false makes the dose pending again while its window is open,
    otherwise missed. Patient only."""
    dose = dose_service.get_owned_dose(db, user, dose_id)
    dose_service.confirm_dose(db, dose, taken=data.taken)
    db.commit()
    return _out(db, [dose])[0]


@router.post("/{dose_id}/skip", response_model=DoseOut)
def skip_dose(
    dose_id: uuid.UUID,
    data: DoseActionIn | None = None,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    """The patient chose not to take a pending dose. Optional body: `client_event_id` for safe retries."""
    dose = dose_service.get_owned_dose(db, user, dose_id)
    _applied_once(db, dose, data, lambda: dose_service.skip_dose(db, dose))
    return _out(db, [dose])[0]
