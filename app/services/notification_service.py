"""In-app notifications (plan section 6.6).

Every notification has a fixed text id that doubles as its dedup key, so writers use
`INSERT ... ON CONFLICT (id) DO NOTHING` and a job that runs twice never alerts twice:

* `dose_missed:<dose_id>`                           -> the patient
* `caregiver_missed:<dose_id>:<caregiver_id>`       -> each caregiver with notify_on_missed
* `low_supply:<slot_id>:<owner local YYYY-MM-DD>`   -> the bottle owner, at most once per local day
* `device_offline:<device_id>:<owner local YYYY-MM-DD>` -> the bottle owner, at most once per local day

Services never commit; routers and jobs do.
"""

import uuid
from collections import defaultdict
from datetime import UTC, datetime, timedelta

from sqlalchemy import func, select, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from app.core import timeutil
from app.exceptions import NotFound
from app.models import Caregiver, Device, DoseLog, Notification, Slot, User, UserSettings

DEFAULT_LOW_SUPPLY_PILLS = 5
DEVICE_OFFLINE_AFTER = timedelta(minutes=30)


# ---------------------------------------------------------------- writing


def create_notification(
    db: Session,
    *,
    key: str,
    user_id: uuid.UUID,
    type: str,
    medicine_name: str | None = None,
    slot_number: int | None = None,
    scheduled_at: datetime | None = None,
    patient_id: uuid.UUID | None = None,
) -> bool:
    """Insert the notification `key` unless it already exists. True if a row was inserted."""
    statement = (
        insert(Notification)
        .values(
            id=key,
            user_id=user_id,
            type=type,
            created_at=timeutil.utcnow(),
            medicine_name=medicine_name,
            slot_number=slot_number,
            scheduled_at=scheduled_at,
            patient_id=patient_id,
        )
        .on_conflict_do_nothing(index_elements=[Notification.id])
        .returning(Notification.id)
    )
    return db.execute(statement).scalar_one_or_none() is not None


def notify_dose_missed(db: Session, doses: list[DoseLog]) -> int:
    """`dose_missed` for each dose's patient and `caregiver_missed` for each caregiver who wants it.

    Doses must have schedule, medicine and slot loaded (dose_service.mark_missed_doses does that).
    Returns how many notifications were inserted.
    """
    if not doses:
        return 0
    patient_ids = {dose.schedule.medicine.user_id for dose in doses}
    caregivers: dict[uuid.UUID, list[uuid.UUID]] = defaultdict(list)
    links = db.execute(
        select(Caregiver.patient_id, Caregiver.caregiver_id)
        .where(Caregiver.patient_id.in_(patient_ids), Caregiver.notify_on_missed.is_(True))
        .order_by(Caregiver.caregiver_id)
    )
    for patient_id, caregiver_id in links:
        caregivers[patient_id].append(caregiver_id)

    inserted = 0
    for dose in doses:
        patient_id = dose.schedule.medicine.user_id
        details = {
            "medicine_name": dose.schedule.medicine.name,
            "slot_number": dose.schedule.slot.slot_number,
            "scheduled_at": dose.scheduled_at,
        }
        inserted += create_notification(
            db, key=f"dose_missed:{dose.id}", user_id=patient_id, type="dose_missed", **details
        )
        for caregiver_id in caregivers[patient_id]:
            inserted += create_notification(
                db,
                key=f"caregiver_missed:{dose.id}:{caregiver_id}",
                user_id=caregiver_id,
                type="caregiver_missed",
                patient_id=patient_id,
                **details,
            )
    return inserted


def notify_low_supply(db: Session, slot: Slot, now: datetime | None = None) -> bool:
    """`low_supply` for the bottle owner when pills_remaining <= their low_supply_pills (default 5).

    At most one per slot per owner-local day. Call after the slot's pills_remaining changed.
    """
    owner_id = slot.device.owner_id
    if slot.medicine_id is None or owner_id is None:
        return False
    tz_name, threshold = db.execute(
        select(User.timezone, UserSettings.low_supply_pills)
        .outerjoin(UserSettings, UserSettings.user_id == User.id)
        .where(User.id == owner_id)
    ).one()
    if threshold is None:
        threshold = DEFAULT_LOW_SUPPLY_PILLS
    if slot.pills_remaining > threshold:
        return False
    day = timeutil.local_today(tz_name, now)
    return create_notification(
        db,
        key=f"low_supply:{slot.id}:{day.isoformat()}",
        user_id=owner_id,
        type="low_supply",
        medicine_name=slot.medicine.name,
        slot_number=slot.slot_number,
    )


def notify_devices_offline(db: Session, now: datetime | None = None) -> int:
    """`device_offline` for owners of bottles last seen more than 30 min ago (once per local day).

    Bottles that were never seen (last_seen_at NULL) and unpaired bottles are skipped.
    Returns how many notifications were inserted.
    """
    now = timeutil.utcnow() if now is None else now
    candidates = db.execute(
        select(Device.id, Device.owner_id, User.timezone)
        .join(User, User.id == Device.owner_id)
        .where(Device.last_seen_at < now - DEVICE_OFFLINE_AFTER)
        .order_by(Device.id)
    ).all()
    inserted = 0
    for device_id, owner_id, tz_name in candidates:
        day = timeutil.local_today(tz_name, now)
        inserted += create_notification(
            db, key=f"device_offline:{device_id}:{day.isoformat()}", user_id=owner_id, type="device_offline"
        )
    return inserted


# ---------------------------------------------------------------- reading


def list_notifications(
    db: Session,
    user_id: uuid.UUID,
    *,
    unread_only: bool = False,
    limit: int = 50,
    before: datetime | None = None,
) -> list[Notification]:
    """The user's notifications, newest first. Page with `before` = created_at of the last item."""
    query = select(Notification).where(Notification.user_id == user_id)
    if unread_only:
        query = query.where(Notification.read_at.is_(None))
    if before is not None:
        if before.tzinfo is None:
            before = before.replace(tzinfo=UTC)
        query = query.where(Notification.created_at < before)
    query = query.order_by(Notification.created_at.desc(), Notification.id.desc()).limit(limit)
    return list(db.scalars(query))


def unread_count(db: Session, user_id: uuid.UUID) -> int:
    return db.scalar(
        select(func.count())
        .select_from(Notification)
        .where(Notification.user_id == user_id, Notification.read_at.is_(None))
    )


def mark_read(db: Session, user_id: uuid.UUID, notification_id: str) -> Notification:
    """Mark one of the user's notifications read; an already-read one keeps its original read_at."""
    notification = db.get(Notification, notification_id)
    if notification is None or notification.user_id != user_id:
        raise NotFound("Notification not found.", code="NOTIFICATION_NOT_FOUND")
    if notification.read_at is None:
        notification.read_at = timeutil.utcnow()
        db.flush()
    return notification


def mark_all_read(db: Session, user_id: uuid.UUID) -> int:
    """Mark every unread notification of the user read. Returns how many changed."""
    result = db.execute(
        update(Notification)
        .where(Notification.user_id == user_id, Notification.read_at.is_(None))
        .values(read_at=timeutil.utcnow())
    )
    return result.rowcount
