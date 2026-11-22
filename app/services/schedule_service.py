"""Dose schedules. Every change regenerates the upcoming pending doses straight away."""

import uuid

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.timeutil import utcnow
from app.exceptions import BadRequest, Conflict, NotFound
from app.models import Device, Medicine, Schedule, Slot, User
from app.schemas.schedule import ScheduleCreate, ScheduleUpdate
from app.services import dose_generation
from app.services.medicine_service import get_active_medicine


def _owned_slot(db: Session, user: User, slot_id: uuid.UUID) -> Slot:
    slot = db.scalar(
        select(Slot)
        .join(Device, Slot.device_id == Device.id)
        .where(Slot.id == slot_id, Device.owner_id == user.id)
    )
    if slot is None:
        raise NotFound("Slot not found.", code="SLOT_NOT_FOUND")
    return slot


def _check_slot_holds(slot: Slot, medicine: Medicine) -> None:
    if slot.medicine_id != medicine.id:
        raise Conflict("Put this medicine in the slot before scheduling it.", code="SLOT_MEDICINE_MISMATCH")


def list_schedules(
    db: Session, user: User, active_only: bool = False, medicine_id: uuid.UUID | None = None
) -> list[Schedule]:
    query = select(Schedule).join(Medicine).where(Medicine.user_id == user.id)
    if active_only:
        query = query.where(Schedule.is_active.is_(True))
    if medicine_id is not None:
        query = query.where(Schedule.medicine_id == medicine_id)
    return list(db.scalars(query.order_by(Schedule.start_date, Schedule.id)))


def get_schedule(db: Session, user: User, schedule_id: uuid.UUID) -> Schedule:
    schedule = db.get(Schedule, schedule_id)
    if schedule is None or schedule.medicine.user_id != user.id:
        raise NotFound("Schedule not found.", code="SCHEDULE_NOT_FOUND")
    return schedule


def create_schedule(db: Session, user: User, data: ScheduleCreate) -> Schedule:
    medicine = get_active_medicine(db, user, data.medicine_id)
    slot = _owned_slot(db, user, data.slot_id)
    _check_slot_holds(slot, medicine)
    schedule = Schedule(
        medicine_id=medicine.id,
        slot_id=slot.id,
        times=data.times,
        days_of_week=data.days_of_week,
        start_date=data.start_date,
        end_date=data.end_date,
        every_n_days=data.every_n_days,
    )
    db.add(schedule)
    db.flush()
    dose_generation.regenerate_schedules(db, [schedule.id])
    db.commit()
    db.refresh(schedule)
    return schedule


def update_schedule(db: Session, user: User, schedule_id: uuid.UUID, data: ScheduleUpdate) -> Schedule:
    schedule = get_schedule(db, user, schedule_id)
    medicine = get_active_medicine(db, user, schedule.medicine_id)
    changes = data.model_dump(exclude_unset=True)
    for field in ("times", "days_of_week", "start_date", "every_n_days", "is_active"):
        if changes.get(field) is not None:
            setattr(schedule, field, changes[field])
    if "end_date" in changes:
        schedule.end_date = changes["end_date"]
    if schedule.end_date is not None and schedule.end_date < schedule.start_date:
        raise BadRequest("end_date must be on or after start_date.", code="INVALID_DATES")
    if schedule.is_active:
        _check_slot_holds(schedule.slot, medicine)
    db.flush()
    dose_generation.regenerate_schedules(db, [schedule.id])
    db.commit()
    db.refresh(schedule)
    return schedule


def archive_schedule(db: Session, user: User, schedule_id: uuid.UUID) -> None:
    """Stop the schedule and drop its future pending doses. Past doses stay for adherence."""
    schedule = get_schedule(db, user, schedule_id)
    schedule.is_active = False
    db.flush()
    dose_generation.delete_future_pending(db, [schedule.id], utcnow())
    db.commit()
