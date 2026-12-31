"""Pairing bottles, their slots, and refills."""

import uuid
from datetime import datetime, timedelta

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.security import hash_token, verify_token_hash
from app.core.timeutil import utcnow
from app.exceptions import BadRequest, Conflict, NotFound
from app.models import Device, Slot, User
from app.schemas.device import DeviceOut, DevicePairRequest, DeviceUpdate, SlotAssign, SlotOut
from app.services.medicine_service import deactivate_slot_schedules, get_active_medicine

ONLINE_WINDOW = timedelta(minutes=10)
MAX_PAIRING_ATTEMPTS = 5
PAIRING_FAILED_MESSAGE = "Serial number or pairing code is wrong. Check the code you got with the bottle."


def set_pairing_code(db: Session, device: Device, code: str) -> None:
    """The bottle shows a new code on its screen and registers it here (only while unpaired)."""
    if device.owner_id is not None:
        raise Conflict("This bottle is already paired with an account.", code="DEVICE_ALREADY_PAIRED")
    device.pairing_code_hash = hash_token(code)
    device.pairing_failed_attempts = 0


def is_online(device: Device, now: datetime | None = None) -> bool:
    if device.last_seen_at is None:
        return False
    return (now or utcnow()) - device.last_seen_at <= ONLINE_WINDOW


def to_out(device: Device) -> DeviceOut:
    return DeviceOut(
        id=device.id,
        serial_number=device.serial_number,
        name=device.name,
        firmware_version=device.firmware_version,
        last_seen_at=device.last_seen_at,
        is_online=is_online(device),
        hardware_version=device.hardware_version,
        camera_enabled=device.camera_enabled,
    )


def slot_to_out(slot: Slot) -> SlotOut:
    return SlotOut(
        id=slot.id,
        slot_number=slot.slot_number,
        medicine_id=slot.medicine_id,
        medicine_name=slot.medicine.name if slot.medicine else None,
        pills_remaining=slot.pills_remaining,
    )


def pair_device(db: Session, user: User, data: DevicePairRequest) -> Device:
    serial = data.serial_number.strip().upper()
    device = db.scalar(select(Device).where(Device.serial_number == serial).with_for_update())
    # Same answer for an unknown serial and a wrong code, so serial numbers can't be probed.
    if device is None or device.pairing_code_hash is None:
        raise BadRequest(PAIRING_FAILED_MESSAGE, code="PAIRING_FAILED")
    if not verify_token_hash(data.pairing_code, device.pairing_code_hash):
        # 6 digits is guessable, so a code dies after a few misses and the bottle must make a new one.
        device.pairing_failed_attempts += 1
        if device.pairing_failed_attempts >= MAX_PAIRING_ATTEMPTS:
            device.pairing_code_hash = None
            device.pairing_failed_attempts = 0
        db.commit()
        raise BadRequest(PAIRING_FAILED_MESSAGE, code="PAIRING_FAILED")
    if device.owner_id is not None:
        raise Conflict("This bottle is already paired with an account.", code="DEVICE_ALREADY_PAIRED")
    device.owner_id = user.id
    device.pairing_code_hash = None
    device.pairing_failed_attempts = 0
    # Set by a previous owner: wrong ones would miscount this patient's pills. Also cleared on unpairing, but
    # a deleted account releases its bottles without that.
    device.slot_positions = None
    if data.name:
        device.name = data.name
    db.commit()
    db.refresh(device)
    return device


def list_devices(db: Session, user: User) -> list[Device]:
    return list(db.scalars(select(Device).where(Device.owner_id == user.id).order_by(Device.created_at)))


def get_device(db: Session, user: User, device_id: uuid.UUID) -> Device:
    device = db.get(Device, device_id)
    if device is None or device.owner_id != user.id:
        raise NotFound("Bottle not found.", code="DEVICE_NOT_FOUND")
    return device


def update_device(db: Session, user: User, device_id: uuid.UUID, data: DeviceUpdate) -> Device:
    """Rename the bottle and/or switch its camera on or off."""
    device = get_device(db, user, device_id)
    if data.name is not None:
        device.name = data.name
    if data.camera_enabled is not None:
        device.camera_enabled = data.camera_enabled
    db.commit()
    db.refresh(device)
    return device


def unpair_device(db: Session, user: User, device_id: uuid.UUID) -> None:
    """Release the bottle. Slots are emptied and their schedules stopped, so the next owner
    never receives this patient's doses. A new pairing code must be set before re-pairing."""
    device = get_device(db, user, device_id)
    deactivate_slot_schedules(db, [slot.id for slot in device.slots])
    for slot in device.slots:
        slot.medicine_id = None
        slot.pills_remaining = 0
    device.owner_id = None
    device.slot_positions = None
    db.commit()


def list_slots(db: Session, user: User, device_id: uuid.UUID) -> list[Slot]:
    device = get_device(db, user, device_id)
    return sorted(device.slots, key=lambda slot: slot.slot_number)


def get_slot(db: Session, user: User, device_id: uuid.UUID, slot_number: int) -> Slot:
    device = get_device(db, user, device_id)
    slot = next((s for s in device.slots if s.slot_number == slot_number), None)
    if slot is None:
        raise NotFound(f"This bottle has no slot {slot_number}.", code="SLOT_NOT_FOUND")
    return slot


def assign_slot(db: Session, user: User, device_id: uuid.UUID, slot_number: int, data: SlotAssign) -> Slot:
    slot = get_slot(db, user, device_id, slot_number)

    if data.medicine_id is None:  # empty the slot
        deactivate_slot_schedules(db, [slot.id])
        slot.medicine_id = None
        slot.pills_remaining = 0
        db.commit()
        db.refresh(slot)
        return slot

    medicine = get_active_medicine(db, user, data.medicine_id)
    if slot.medicine_id is not None and slot.medicine_id != medicine.id:
        raise Conflict(
            f"Slot {slot_number} already has a medicine assigned. Empty it first.", code="SLOT_OCCUPIED"
        )
    elsewhere = db.scalar(select(Slot).where(Slot.medicine_id == medicine.id, Slot.id != slot.id))
    if elsewhere is not None:
        raise Conflict("This medicine is already in another slot.", code="MEDICINE_IN_OTHER_SLOT")

    slot.medicine_id = medicine.id
    if data.pills_remaining is not None:
        slot.pills_remaining = data.pills_remaining
    db.commit()
    db.refresh(slot)
    return slot


def refill_slot(db: Session, user: User, device_id: uuid.UUID, slot_number: int, pills: int) -> Slot:
    slot = get_slot(db, user, device_id, slot_number)
    if slot.medicine_id is None:
        raise Conflict("Put a medicine in this slot before refilling it.", code="SLOT_EMPTY")
    slot.pills_remaining = pills
    db.commit()
    db.refresh(slot)
    return slot
