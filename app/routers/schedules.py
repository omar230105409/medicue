import uuid

from fastapi import APIRouter, Depends, Query, status
from sqlalchemy.orm import Session

from app.core.deps import get_current_user
from app.database import get_db
from app.models import User
from app.schemas.schedule import ScheduleCreate, ScheduleOut, ScheduleUpdate
from app.services import schedule_service

router = APIRouter(prefix="/schedules", tags=["schedules"])


@router.post("", response_model=ScheduleOut, status_code=status.HTTP_201_CREATED)
def create_schedule(
    data: ScheduleCreate, user: User = Depends(get_current_user), db: Session = Depends(get_db)
):
    """Create a schedule for a medicine that sits in a bottle slot. Today's and tomorrow's
    upcoming doses are created at once."""
    return schedule_service.create_schedule(db, user, data)


@router.get("", response_model=list[ScheduleOut])
def list_schedules(
    active_only: bool = Query(False),
    medicine_id: uuid.UUID | None = Query(None),
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    return schedule_service.list_schedules(db, user, active_only, medicine_id)


@router.get("/{schedule_id}", response_model=ScheduleOut)
def get_schedule(
    schedule_id: uuid.UUID, user: User = Depends(get_current_user), db: Session = Depends(get_db)
):
    return schedule_service.get_schedule(db, user, schedule_id)


@router.patch("/{schedule_id}", response_model=ScheduleOut)
def update_schedule(
    schedule_id: uuid.UUID,
    data: ScheduleUpdate,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    """Change times, days, dates, repeat interval or pause it (is_active). Upcoming doses are rebuilt."""
    return schedule_service.update_schedule(db, user, schedule_id, data)


@router.delete("/{schedule_id}", status_code=status.HTTP_204_NO_CONTENT)
def archive_schedule(
    schedule_id: uuid.UUID, user: User = Depends(get_current_user), db: Session = Depends(get_db)
):
    """Stop the schedule. Past doses are kept for the history."""
    schedule_service.archive_schedule(db, user, schedule_id)
