"""Medicines a patient takes. Deleting archives, so dose history and adherence survive."""

import uuid

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.timeutil import utcnow
from app.exceptions import Conflict, NotFound
from app.models import Medicine, MedicineCatalog, Schedule, Slot, User
from app.schemas.medicine import MedicineCreate, MedicineUpdate
from app.services import dose_generation


def list_medicines(db: Session, user: User, include_archived: bool = False) -> list[Medicine]:
    query = select(Medicine).where(Medicine.user_id == user.id)
    if not include_archived:
        query = query.where(Medicine.is_active.is_(True))
    return list(db.scalars(query.order_by(Medicine.name)))


def get_medicine(db: Session, user: User, medicine_id: uuid.UUID) -> Medicine:
    medicine = db.get(Medicine, medicine_id)
    if medicine is None or medicine.user_id != user.id:
        raise NotFound("Medicine not found.", code="MEDICINE_NOT_FOUND")
    return medicine


def get_active_medicine(db: Session, user: User, medicine_id: uuid.UUID) -> Medicine:
    medicine = get_medicine(db, user, medicine_id)
    if not medicine.is_active:
        raise Conflict("This medicine is archived.", code="MEDICINE_ARCHIVED")
    return medicine


def create_medicine(db: Session, user: User, data: MedicineCreate) -> Medicine:
    name = data.name
    if data.catalog_id is not None:
        item = db.get(MedicineCatalog, data.catalog_id)
        if item is None:
            raise NotFound("Catalog item not found.", code="CATALOG_ITEM_NOT_FOUND")
        if not name:
            name = f"{item.name} {item.strength}" if item.strength else item.name
    medicine = Medicine(
        user_id=user.id,
        catalog_id=data.catalog_id,
        name=name,
        pills_amount_taken=data.pills_amount_taken,
        notes=data.notes,
    )
    db.add(medicine)
    db.commit()
    db.refresh(medicine)
    return medicine


def update_medicine(db: Session, user: User, medicine_id: uuid.UUID, data: MedicineUpdate) -> Medicine:
    medicine = get_active_medicine(db, user, medicine_id)
    for field, value in data.model_dump(exclude_unset=True).items():
        if value is None and field != "notes":
            continue  # required columns: null means "leave as is"
        setattr(medicine, field, value)
    db.commit()
    db.refresh(medicine)
    return medicine


def archive_medicine(db: Session, user: User, medicine_id: uuid.UUID) -> None:
    """Stop the medicine: its schedules stop, future doses go, it leaves its slot. History is kept."""
    medicine = get_medicine(db, user, medicine_id)
    if not medicine.is_active:
        return
    now = utcnow()
    medicine.is_active = False
    medicine.archived_at = now
    schedule_ids = [s.id for s in medicine.schedules]
    for schedule in medicine.schedules:
        schedule.is_active = False
    for slot in db.scalars(select(Slot).where(Slot.medicine_id == medicine.id)):
        slot.medicine_id = None
        slot.pills_remaining = 0
    db.flush()
    dose_generation.delete_future_pending(db, schedule_ids, now)
    db.commit()


def deactivate_slot_schedules(db: Session, slot_ids: list[uuid.UUID]) -> None:
    """Stop every active schedule that uses these slots and drop their future pending doses."""
    if not slot_ids:
        return
    schedules = list(db.scalars(select(Schedule).where(Schedule.slot_id.in_(slot_ids), Schedule.is_active)))
    for schedule in schedules:
        schedule.is_active = False
    db.flush()
    dose_generation.delete_future_pending(db, [s.id for s in schedules], utcnow())
