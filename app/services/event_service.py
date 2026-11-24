"""What the bottle reports, and what it downloads.

Events may arrive late (stored offline), out of order and more than once. Each one is stored
once (unique key), processed in time order, and a slot opening confirms the dose it belongs to.
"""

from datetime import datetime, timedelta

from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session, selectinload

from app.core.timeutil import utcnow
from app.exceptions import Conflict
from app.models import Device, DoseLog, Medicine, Schedule, ScheduleEvent, Slot, UserSettings
from app.schemas.device_api import (
    DeviceDoseOut,
    DeviceEventIn,
    DeviceEventsResult,
    DeviceScheduleOut,
    DeviceSettingsOut,
    RejectedEvent,
)
from app.services import dose_service

MAX_FUTURE = timedelta(minutes=5)
MAX_AGE = timedelta(days=7)
MAX_SNOOZES = 3
LOOKAHEAD = timedelta(hours=24)
LOOKBACK = timedelta(hours=5)  # doses still inside their window


def _store(db: Session, device: Device, event: DeviceEventIn) -> ScheduleEvent | None:
    """Insert the event; None if the bottle already sent it."""
    event_id = db.scalar(
        insert(ScheduleEvent)
        .values(
            device_id=device.id,
            slot_number=event.slot_number,
            type=event.type,
            occurred_at=event.occurred_at,
        )
        .on_conflict_do_nothing(constraint="device_events_device_id_slot_number_type_occurred_at_key")
        .returning(ScheduleEvent.id)
    )
    return db.get(ScheduleEvent, event_id) if event_id is not None else None


def _match(db: Session, slot: Slot, stored: ScheduleEvent) -> DoseLog | None:
    dose = dose_service.find_dose_for_removal(db, slot.id, stored.occurred_at)
    if dose is None:
        return None
    try:
        dose_service.mark_taken(db, dose, taken_at=stored.occurred_at, source="device")
    except Conflict:
        return None
    stored.matched_dose_id = dose.id
    stored.schedule_id = dose.schedule_id
    return dose


def ingest_events(
    db: Session, device: Device, events: list[DeviceEventIn], now: datetime | None = None
) -> DeviceEventsResult:
    now = now or utcnow()
    slots = {slot.slot_number: slot for slot in device.slots}
    saved = duplicates = 0
    rejected: list[RejectedEvent] = []
    matched = []

    for index, event in sorted(enumerate(events), key=lambda pair: pair[1].occurred_at):
        if event.occurred_at > now + MAX_FUTURE:
            rejected.append(RejectedEvent(index=index, reason="occurred_at is in the future; sync the clock"))
            continue
        if event.occurred_at < now - MAX_AGE:
            rejected.append(RejectedEvent(index=index, reason="occurred_at is older than 7 days"))
            continue
        if event.slot_number is not None and event.slot_number not in slots:
            rejected.append(RejectedEvent(index=index, reason=f"this bottle has no slot {event.slot_number}"))
            continue

        stored = _store(db, device, event)
        if stored is None:
            duplicates += 1
            continue
        saved += 1
        slot = slots.get(event.slot_number)
        if event.type == "slot_opened" and slot is not None and device.owner_id is not None:
            dose = _match(db, slot, stored)
            if dose is not None:
                matched.append(dose.id)

    db.flush()
    rejected.sort(key=lambda item: item.index)
    return DeviceEventsResult(saved=saved, duplicates=duplicates, rejected=rejected, matched_dose_ids=matched)


def get_device_schedule(db: Session, device: Device, now: datetime | None = None) -> DeviceScheduleOut:
    now = now or utcnow()
    settings = db.get(UserSettings, device.owner_id) if device.owner_id else None
    out_settings = DeviceSettingsOut(
        buzzer=settings.buzzer if settings else True,
        led_color=settings.led_color if settings else "blue",
        snooze_min=settings.snooze_min if settings else 10,
        max_snoozes=MAX_SNOOZES,
        quiet_hours_start=settings.quiet_hours_start if settings else None,
        quiet_hours_end=settings.quiet_hours_end if settings else None,
    )
    if device.owner_id is None:
        return DeviceScheduleOut(
            server_time=now,
            settings=out_settings,
            doses=[],
            pairing_code_needed=device.pairing_code_hash is None,
        )

    doses = db.scalars(
        select(DoseLog)
        .join(Schedule, DoseLog.schedule_id == Schedule.id)
        .join(Slot, Schedule.slot_id == Slot.id)
        .join(Medicine, Medicine.id == Schedule.medicine_id)
        .where(
            Slot.device_id == device.id,
            Schedule.is_active.is_(True),
            Schedule.medicine_id == Slot.medicine_id,
            Medicine.user_id == device.owner_id,  # never another (previous) owner's doses
            DoseLog.status == "pending",
            DoseLog.scheduled_at >= now - LOOKBACK,
            DoseLog.scheduled_at <= now + LOOKAHEAD,
        )
        .options(selectinload(DoseLog.schedule).selectinload(Schedule.slot))
        .options(selectinload(DoseLog.schedule).selectinload(Schedule.medicine))
        .order_by(DoseLog.scheduled_at)
    ).all()

    out_doses = []
    for dose in doses:
        window = dose_service.window_for(db, dose)
        if window.end <= now:
            continue  # the missed-dose job will close it; stop reminding
        out_doses.append(
            DeviceDoseOut(
                dose_id=dose.id,
                slot_number=dose.schedule.slot.slot_number,
                scheduled_at=dose.scheduled_at,
                window_end=window.end,
                pills=dose.schedule.medicine.pills_amount_taken,
            )
        )
    return DeviceScheduleOut(server_time=now, settings=out_settings, doses=out_doses)
