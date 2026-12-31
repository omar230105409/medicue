import uuid
from datetime import date

from fastapi import APIRouter, Depends, Query, Request
from fastapi import status as http_status
from sqlalchemy.orm import Session

from app.constants import DoseStatus
from app.core import timeutil
from app.core.deps import get_current_user
from app.core.rate_limit import ACCEPT_INVITE_LIMIT, ADD_CAREGIVER_LIMIT, INVITE_LIMIT, limiter, user_key
from app.database import get_db
from app.models import Caregiver, User
from app.routers.doses import FromDay, ToDay, _day_range, _out
from app.routers.reports import ReportDay, ReportWeek, day_or_today, week_monday
from app.schemas.caregiver import (
    CaregiverAdd,
    CaregiverOut,
    CaregiverUpdate,
    InviteAccept,
    InviteOut,
    PatientInviteOut,
    PatientLinkOut,
)
from app.schemas.dose import AdherenceOut, DoseOut
from app.schemas.report import DailyReportOut, DayReportOut, StreakOut, WeeklyReportOut
from app.services import caregiver_service, dose_service, report_service

router = APIRouter(prefix="/caregivers", tags=["caregivers"])


def _link_view(user: User, link: Caregiver) -> CaregiverOut | PatientLinkOut | PatientInviteOut:
    """The link from the caller's side: the patient sees the caregiver and vice versa.

    A caregiver who has not accepted yet sees less of the patient (no phone number): until they
    accept, the link is meant to give them no more than no link would.
    """
    if link.patient_id == user.id:
        return CaregiverOut.model_validate(link)
    if link.status != "accepted":
        return PatientInviteOut.model_validate(link)
    return PatientLinkOut.model_validate(link)


@router.post("", response_model=CaregiverOut, status_code=http_status.HTTP_201_CREATED)
@limiter.limit(ADD_CAREGIVER_LIMIT)
def add_caregiver(
    request: Request,
    body: CaregiverAdd,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    """Invite an existing account, found by email, to see your doses. The link starts 'pending' and the
    caregiver gets a caregiver_invite notification; nothing is shared until they accept. Limited to 10
    per minute."""
    link = caregiver_service.add_caregiver(db, user, body.email, body.notify_on_missed)
    db.commit()
    return link


@router.get("", response_model=list[CaregiverOut])
def list_caregivers(user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    """Your caregivers, with pending invites (status 'pending') that they have not accepted yet."""
    return caregiver_service.list_caregivers(db, user.id)


@router.get("/patients", response_model=list[PatientLinkOut])
def list_patients(user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    """The patients whose doses you can see (accepted links only)."""
    return caregiver_service.list_patients(db, user.id)


@router.get("/invites", response_model=list[PatientInviteOut])
def list_invites(user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    """Invites from patients that wait for you to accept (POST /caregivers/{link_id}/accept) or
    decline (DELETE /caregivers/{link_id})."""
    return caregiver_service.list_invites(db, user.id)


@router.post("/{link_id}/accept", response_model=PatientLinkOut)
def accept_link(link_id: uuid.UUID, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    """The invited caregiver accepts. Only the caregiver of the link can; for anyone else it is 404.
    Accepting twice is harmless. The patient gets a caregiver_accepted notification."""
    link = caregiver_service.accept_link(db, user, link_id)
    db.commit()
    return link


@router.get("/patients/{patient_id}/doses/today", response_model=list[DoseOut])
def patient_today(
    patient_id: uuid.UUID, user: User = Depends(get_current_user), db: Session = Depends(get_db)
):
    """A linked patient's doses for the patient's local today."""
    patient = caregiver_service.ensure_caregiver_of(db, user, patient_id)
    return _out(db, dose_service.list_today(db, patient.id, patient.timezone))


@router.get("/patients/{patient_id}/doses", response_model=list[DoseOut])
def patient_doses(
    patient_id: uuid.UUID,
    start_day: date | None = FromDay,
    end_day: date | None = ToDay,
    status: DoseStatus | None = Query(None),
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    """A linked patient's dose history over local days `from`..`to` in the PATIENT's timezone
    (default: the last 7 days; at most 92 days), oldest first."""
    patient = caregiver_service.ensure_caregiver_of(db, user, patient_id)
    start_day, end_day = _day_range(patient, start_day, end_day)
    start = timeutil.local_day_bounds_utc(start_day, patient.timezone)[0]
    end = timeutil.local_day_bounds_utc(end_day, patient.timezone)[1]
    return _out(db, dose_service.list_doses(db, patient.id, start=start, end=end, status=status))


@router.get("/patients/{patient_id}/adherence", response_model=AdherenceOut)
def patient_adherence(
    patient_id: uuid.UUID,
    start_day: date | None = FromDay,
    end_day: date | None = ToDay,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    """A linked patient's adherence over local days `from`..`to` in the PATIENT's timezone."""
    patient = caregiver_service.ensure_caregiver_of(db, user, patient_id)
    start_day, end_day = _day_range(patient, start_day, end_day)
    return dose_service.calculate_adherence(
        db, patient.id, start_day=start_day, end_day=end_day, tz_name=patient.timezone
    )


@router.get("/patients/{patient_id}/reports/daily", response_model=DailyReportOut)
def patient_daily_report(
    patient_id: uuid.UUID,
    day: date | None = ReportDay,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    """A linked patient's report for one local day (the PATIENT's timezone; default: their today)."""
    patient = caregiver_service.ensure_caregiver_of(db, user, patient_id)
    return report_service.daily_report(db, patient, day_or_today(patient, day))


@router.get("/patients/{patient_id}/reports/weekly", response_model=WeeklyReportOut)
def patient_weekly_report(
    patient_id: uuid.UUID,
    week: str | None = ReportWeek,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    """A linked patient's ISO-week report (default: the patient's current week)."""
    patient = caregiver_service.ensure_caregiver_of(db, user, patient_id)
    return report_service.weekly_report(db, patient, week_monday(patient, week))


@router.get("/patients/{patient_id}/reports", response_model=list[DayReportOut])
def patient_day_reports(
    patient_id: uuid.UUID,
    start_day: date | None = FromDay,
    end_day: date | None = ToDay,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    """A linked patient's report per local day `from`..`to` (default: last 7 days; at most 92)."""
    patient = caregiver_service.ensure_caregiver_of(db, user, patient_id)
    start_day, end_day = _day_range(patient, start_day, end_day)
    return report_service.day_reports(db, patient, start_day=start_day, end_day=end_day)


@router.get("/patients/{patient_id}/streak", response_model=StreakOut)
def patient_streak(
    patient_id: uuid.UUID, user: User = Depends(get_current_user), db: Session = Depends(get_db)
):
    """A linked patient's streak of days with every dose taken."""
    patient = caregiver_service.ensure_caregiver_of(db, user, patient_id)
    return report_service.streak(db, patient)


@router.post("/invites", response_model=InviteOut, status_code=http_status.HTTP_201_CREATED)
@limiter.limit(INVITE_LIMIT, key_func=user_key)
def create_invite(request: Request, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    """A one-time code (valid 48 hours) to give a caregiver, who enters it at POST /caregivers/accept.
    Your older unused code stops working."""
    code, invite = caregiver_service.create_invite(db, user)
    db.commit()
    return InviteOut(code=code, expires_at=invite.expires_at)


@router.delete("/invites", status_code=http_status.HTTP_204_NO_CONTENT)
def cancel_invites(user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    """Stop your unused invite code from working."""
    caregiver_service.cancel_invites(db, user)
    db.commit()


@router.post("/accept", response_model=PatientLinkOut, status_code=http_status.HTTP_201_CREATED)
@limiter.limit(ACCEPT_INVITE_LIMIT)
def accept_invite(
    request: Request,
    body: InviteAccept,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    """Enter a patient's invite code to look after them. Limited to 10 tries per minute."""
    link = caregiver_service.accept_invite(db, user, body.code)
    db.commit()
    return link


@router.patch("/{link_id}", response_model=CaregiverOut | PatientLinkOut | PatientInviteOut)
def update_link(
    link_id: uuid.UUID,
    body: CaregiverUpdate,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    """Either side turns missed-dose alerts on or off. Returns the link as the caller sees it."""
    link = caregiver_service.update_link(db, user, link_id, body.notify_on_missed)
    db.commit()
    return _link_view(user, link)


@router.delete("/{link_id}", status_code=http_status.HTTP_204_NO_CONTENT)
def remove_link(link_id: uuid.UUID, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    """Either side ends the link; the caregiver loses access at once. On a pending link this declines
    (caregiver) or cancels (patient) the invite."""
    caregiver_service.remove_link(db, user, link_id)
    db.commit()
