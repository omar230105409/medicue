"""What the bottle reports, and what it downloads.

Events may arrive late (stored offline), out of order and more than once. Each one is stored
once (unique key), processed in time order, and an opening confirms the dose it belongs to:

* slot_opened (lid bottle, one lid per slot): the open dose of that slot.
* drawer_opened (drawer bottle, one drawer for all slots, camera on top): the drawer rule below, unless
  the camera decides (CAMERA_MODE=on, camera enabled, photo consent). Then the photo taken after the
  drawer closes decides (camera_service), or the drawer rule after camera_result_timeout_minutes.

Drawer rule: the open doses due at the opening across the bottle's slots. Exactly one -> taken
(verified_by 'device'); several -> each taken, flagged needs_confirmation, and the patient is asked.

An opening is decided once. A camera_error event with no slot at the opening's time is the marker that the
drawer rule decided it (mark_decided); the camera and the drawer_fallback job skip marked openings.
"""

import uuid
from datetime import datetime, timedelta

from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session, selectinload

from app.config import settings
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
from app.services import dose_service, notification_service

MAX_FUTURE = timedelta(minutes=5)
MAX_AGE = timedelta(days=7)
MAX_SNOOZES = 3
LOOKAHEAD = timedelta(hours=24)
LOOKBACK = timedelta(hours=5)  # doses still inside their window


def record_event(
    db: Session,
    device_id: uuid.UUID,
    type: str,
    occurred_at: datetime,
    slot_number: int | None = None,
    **fields,
) -> ScheduleEvent | None:
    """Insert an event once (unique device/slot/type/occurred_at); None if it is already stored."""
    event_id = db.scalar(
        insert(ScheduleEvent)
        .values(device_id=device_id, slot_number=slot_number, type=type, occurred_at=occurred_at, **fields)
        .on_conflict_do_nothing(constraint="device_events_device_id_slot_number_type_occurred_at_key")
        .returning(ScheduleEvent.id)
    )
    return db.get(ScheduleEvent, event_id) if event_id is not None else None


def _store(db: Session, device: Device, event: DeviceEventIn) -> ScheduleEvent | None:
    """Insert the event; None if the bottle already sent it."""
    return record_event(db, device.id, event.type, event.occurred_at, event.slot_number)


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


# ---------------------------------------------------------------- drawer bottle


def camera_usable(device: Device) -> bool:
    """Photos of this bottle may be read: CAMERA_MODE is not off, the camera is enabled and the owner
    agreed to photos."""
    owner = device.owner
    return (
        settings.camera_mode != "off"
        and device.camera_enabled
        and owner is not None
        and owner.photo_consent_at is not None
    )


def camera_decides(device: Device) -> bool:
    """The camera, not the drawer rule, decides this bottle's doses (CAMERA_MODE=on)."""
    return settings.camera_mode == "on" and camera_usable(device)


def decide_by_drawer(db: Session, due: list[tuple[DoseLog, datetime]]) -> list[DoseLog]:
    """The drawer rule for open doses that were due when the drawer opened, each with that moment.

    One dose -> taken (verified_by 'device'). Several -> we can't tell which pills were taken, so each
    is taken with needs_confirmation and a dose_unconfirmed notification. Returns the doses recorded.
    """
    unsure = len(due) > 1
    taken = []
    for dose, at in due:
        try:
            dose_service.mark_taken(
                db, dose, taken_at=at, source="device", verified_by="device", needs_confirmation=unsure
            )
        except Conflict:
            continue
        if unsure:
            notification_service.notify_dose_unconfirmed(db, dose)
        taken.append(dose)
    return taken


def due_doses(db: Session, device: Device, at: datetime) -> list[tuple[DoseLog, datetime]]:
    """Open doses of the bottle's slots whose window contains `at`, each with `at`."""
    due = []
    for slot in sorted(device.slots, key=lambda item: item.slot_number):
        dose = dose_service.find_dose_for_removal(db, slot.id, at)
        if dose is not None:
            due.append((dose, at))
    return due


def apply_drawer_rule(db: Session, device: Device, opening: ScheduleEvent) -> list[DoseLog]:
    """Decide the doses of a drawer opening with the drawer rule; links a single match to the event."""
    doses = decide_by_drawer(db, due_doses(db, device, opening.occurred_at))
    if len(doses) == 1:
        opening.matched_dose_id = doses[0].id
        opening.schedule_id = doses[0].schedule_id
    return doses


def mark_decided(db: Session, device_id: uuid.UUID, at: datetime) -> ScheduleEvent | None:
    """Mark the drawer opening at `at` as decided by the drawer rule (or not to be decided at all): a
    camera_error event with no slot. None if it was already marked."""
    return record_event(db, device_id, "camera_error", at)


def _drawer_opened(db: Session, device: Device, stored: ScheduleEvent) -> list[DoseLog]:
    if camera_decides(device):
        return []  # the photo after the drawer closes decides, or drawer_fallback after the timeout
    # The drawer rule decides now, so mark the opening decided in every mode, not only CAMERA_MODE=on
    # (camera disabled or no photo consent). drawer_fallback looks back 7 days for unmarked openings:
    # without the marker, switching CAMERA_MODE from off/shadow to on would run the drawer rule again on
    # openings it already decided and re-take doses the patient has since answered "not taken". So only
    # openings the camera was meant to decide stay unmarked.
    mark_decided(db, device.id, stored.occurred_at)
    return apply_drawer_rule(db, device, stored)


# ---------------------------------------------------------------- ingest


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
        if device.owner_id is None:
            if event.type == "drawer_opened":
                mark_decided(db, device.id, event.occurred_at)  # no doses now; never decide it after pairing
            continue
        slot = slots.get(event.slot_number)
        if event.type == "slot_opened" and slot is not None:
            dose = _match(db, slot, stored)
            if dose is not None:
                matched.append(dose.id)
        elif event.type == "drawer_opened":
            matched.extend(dose.id for dose in _drawer_opened(db, device, stored))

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
                snoozed_until=dose.snoozed_until,
            )
        )
    return DeviceScheduleOut(server_time=now, settings=out_settings, doses=out_doses)
