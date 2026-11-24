"""Small helpers that insert rows directly, for tests that need data but aren't testing creation."""

from datetime import date, datetime

from sqlalchemy.orm import Session

from app.core.security import hash_token
from app.models import Device, DoseLog, Medicine, MedicineCatalog, Schedule, Slot, User

DEVICE_SECRET = "test-device-secret"
PAIRING_CODE = "482913"


def make_device(
    db: Session,
    owner: User | None = None,
    serial: str = "MC-TEST-0001",
    slots: int = 4,
    pairing_code: str | None = PAIRING_CODE,
) -> Device:
    device = Device(
        serial_number=serial,
        owner_id=owner.id if owner else None,
        device_secret_hash=hash_token(DEVICE_SECRET),
        pairing_code_hash=hash_token(pairing_code) if pairing_code else None,
    )
    device.slots = [Slot(slot_number=n) for n in range(1, slots + 1)]
    db.add(device)
    db.commit()
    db.refresh(device)
    return device


def make_medicine(db: Session, user: User, name: str = "Panadol", pills: int = 1, **extra) -> Medicine:
    medicine = Medicine(user_id=user.id, name=name, pills_amount_taken=pills, **extra)
    db.add(medicine)
    db.commit()
    db.refresh(medicine)
    return medicine


def put_in_slot(db: Session, slot: Slot, medicine: Medicine, pills: int = 30) -> Slot:
    slot.medicine_id = medicine.id
    slot.pills_remaining = pills
    db.commit()
    db.refresh(slot)
    return slot


def make_schedule(
    db: Session,
    medicine: Medicine,
    slot: Slot,
    times: list[str] | None = None,
    days_of_week: list[int] | None = None,
    start_date: date | None = None,
    end_date: date | None = None,
    every_n_days: int = 1,
    is_active: bool = True,
) -> Schedule:
    schedule = Schedule(
        medicine_id=medicine.id,
        slot_id=slot.id,
        times=times or ["08:00"],
        days_of_week=days_of_week or [1, 2, 3, 4, 5, 6, 7],
        start_date=start_date or date(2026, 1, 1),
        end_date=end_date,
        every_n_days=every_n_days,
        is_active=is_active,
    )
    db.add(schedule)
    db.commit()
    db.refresh(schedule)
    return schedule


def make_catalog_item(db: Session, name: str, generic_name: str | None = None, **extra) -> MedicineCatalog:
    item = MedicineCatalog(name=name, generic_name=generic_name, **extra)
    db.add(item)
    db.commit()
    db.refresh(item)
    return item


def make_dose_log(
    db: Session, schedule: Schedule, scheduled_at: datetime, status: str = "pending", **extra
) -> DoseLog:
    dose = DoseLog(schedule_id=schedule.id, scheduled_at=scheduled_at, status=status, **extra)
    db.add(dose)
    db.commit()
    db.refresh(dose)
    return dose


def make_slot_schedule(
    db: Session,
    owner: User,
    serial: str = "MC-DOSE-0001",
    name: str = "Panadol",
    pills_per_dose: int = 1,
    pills_in_slot: int = 30,
    **schedule_kwargs,
) -> Schedule:
    """A bottle owned by `owner` (serial must be unique per test) with `name` in slot 1 and a schedule."""
    device = make_device(db, owner=owner, serial=serial, slots=2)
    medicine = make_medicine(db, owner, name=name, pills=pills_per_dose)
    slot_one = next(slot for slot in device.slots if slot.slot_number == 1)
    slot = put_in_slot(db, slot_one, medicine, pills=pills_in_slot)
    return make_schedule(db, medicine, slot, **schedule_kwargs)


def set_missed_after(db: Session, user: User, minutes: int) -> None:
    db.refresh(user)
    user.settings.missed_after_min = minutes
    db.commit()


def make_link(db: Session, patient: User, caregiver: User, notify_on_missed: bool = True):
    """A caregiver link: `caregiver` can see `patient`'s doses."""
    from app.models import Caregiver

    link = Caregiver(patient_id=patient.id, caregiver_id=caregiver.id, notify_on_missed=notify_on_missed)
    db.add(link)
    db.commit()
    db.refresh(link)
    return link
