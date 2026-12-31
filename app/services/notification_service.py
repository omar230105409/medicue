"""In-app notifications (plan section 6.6).

Every notification has a fixed text id that doubles as its dedup key, so writers use
`INSERT ... ON CONFLICT (id) DO NOTHING` and a job that runs twice never alerts twice:

* `dose_missed:<dose_id>`                           -> the patient
* `caregiver_missed:<dose_id>:<caregiver_id>`       -> each caregiver with notify_on_missed
* `low_supply:<slot_id>:<owner local YYYY-MM-DD>`   -> the bottle owner, at most once per local day;
  quiet while the slot has a strip reminder from today or yesterday
* `low_supply:strip:<slot_id>:<owner local YYYY-MM-DD>` -> the patient, at most once per local day: the
  camera saw an empty strip or one pill left; details has reason (STRIP_REASONS) and pills_seen
* `device_offline:<device_id>:<owner local YYYY-MM-DD>` -> the bottle owner, at most once per local day
* `dose_unconfirmed:<dose_id>`                      -> the patient: a take the bottle isn't sure about
* `possible_double_dose:<dose_id>`                  -> the patient; `...:<caregiver_id>` -> caregivers
  with notify_on_missed
* `wrong_slot:<snapshot_id>:<slot_number>`          -> the patient: pills left a slot with no dose due;
  details names the dose due in another slot, if any
* `strip_unreadable:<snapshot_id>:<slot_number>`    -> the patient: the camera couldn't count a strip
* `caregiver_invite:<link_id>`                      -> the invited caregiver: a patient asks them to
  accept (migration 0012); patient_id is the patient, details has patient_name
* `caregiver_accepted:<link_id>`                    -> the patient: the caregiver accepted; details has
  caregiver_name

`describe()` turns a notification into the sentence the app shows.

Services never commit; routers and jobs do.
"""

import uuid
from collections import defaultdict
from datetime import UTC, date, datetime, timedelta

from sqlalchemy import exists, func, select, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from app.core import timeutil
from app.exceptions import NotFound
from app.models import Caregiver, Device, DoseLog, Notification, Schedule, Slot, User, UserSettings

DEFAULT_LOW_SUPPLY_PILLS = 5
STRIP_REASONS = ("strip_empty", "strip_last_pill")  # details.reason by pills seen: 0, 1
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
    details: dict | None = None,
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
            details=details,
        )
        .on_conflict_do_nothing(index_elements=[Notification.id])
        .returning(Notification.id)
    )
    return db.execute(statement).scalar_one_or_none() is not None


def _caregivers_to_alert(db: Session, patient_ids: set[uuid.UUID]) -> dict[uuid.UUID, list[uuid.UUID]]:
    """Caregiver ids per patient, for accepted caregivers with notify_on_missed."""
    caregivers: dict[uuid.UUID, list[uuid.UUID]] = defaultdict(list)
    links = db.execute(
        select(Caregiver.patient_id, Caregiver.caregiver_id)
        .where(
            Caregiver.patient_id.in_(patient_ids),
            Caregiver.notify_on_missed.is_(True),
            Caregiver.status == "accepted",  # a pending invite gets no alerts
        )
        .order_by(Caregiver.caregiver_id)
    )
    for patient_id, caregiver_id in links:
        caregivers[patient_id].append(caregiver_id)
    return caregivers


def _dose_details(dose: DoseLog) -> dict:
    return {
        "medicine_name": dose.schedule.medicine.name,
        "slot_number": dose.schedule.slot.slot_number,
        "scheduled_at": dose.scheduled_at,
    }


def notify_dose_missed(db: Session, doses: list[DoseLog]) -> int:
    """`dose_missed` for each dose's patient and `caregiver_missed` for each caregiver who wants it.

    Doses must have schedule, medicine and slot loaded (dose_service.mark_missed_doses does that).
    Returns how many notifications were inserted.
    """
    if not doses:
        return 0
    caregivers = _caregivers_to_alert(db, {dose.schedule.medicine.user_id for dose in doses})
    inserted = 0
    for dose in doses:
        patient_id = dose.schedule.medicine.user_id
        details = _dose_details(dose)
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


def notify_caregiver_invite(db: Session, link: Caregiver) -> bool:
    """`caregiver_invite` for the invited caregiver. `link.patient` must be loaded."""
    return create_notification(
        db,
        key=f"caregiver_invite:{link.id}",
        user_id=link.caregiver_id,
        type="caregiver_invite",
        patient_id=link.patient_id,
        details={"patient_name": link.patient.full_name},
    )


def notify_caregiver_accepted(db: Session, link: Caregiver) -> bool:
    """`caregiver_accepted` for the patient; marks the caregiver's invite notification read."""
    mark_key_read(db, f"caregiver_invite:{link.id}")
    return create_notification(
        db,
        key=f"caregiver_accepted:{link.id}",
        user_id=link.patient_id,
        type="caregiver_accepted",
        details={"caregiver_name": link.caregiver.full_name},
    )


def notify_dose_unconfirmed(db: Session, dose: DoseLog) -> bool:
    """`dose_unconfirmed` for the patient: the dose was recorded but the bottle isn't sure, so the app
    asks "Did you take it?" (answered with POST /doses/{id}/confirm)."""
    return create_notification(
        db,
        key=f"dose_unconfirmed:{dose.id}",
        user_id=dose.schedule.medicine.user_id,
        type="dose_unconfirmed",
        **_dose_details(dose),
    )


def notify_possible_double_dose(db: Session, dose: DoseLog) -> int:
    """`possible_double_dose` for the patient and each caregiver with notify_on_missed: the camera saw
    more pills leave the slot than one dose. Returns how many notifications were inserted."""
    patient_id = dose.schedule.medicine.user_id
    details = _dose_details(dose)
    inserted = create_notification(
        db, key=f"possible_double_dose:{dose.id}", user_id=patient_id, type="possible_double_dose", **details
    )
    for caregiver_id in _caregivers_to_alert(db, {patient_id})[patient_id]:
        inserted += create_notification(
            db,
            key=f"possible_double_dose:{dose.id}:{caregiver_id}",
            user_id=caregiver_id,
            type="possible_double_dose",
            patient_id=patient_id,
            **details,
        )
    return inserted


def notify_wrong_slot(
    db: Session, *, snapshot_id: uuid.UUID, slot: Slot, user_id: uuid.UUID, due: DoseLog | None = None
) -> bool:
    """`wrong_slot` for the patient: pills left `slot` although none of its doses is due.

    medicine_name / slot_number name what was taken. `due` is the dose due in another slot, if any: its
    time goes in scheduled_at, its medicine and slot in details (due_medicine_name, due_slot_number).
    """
    details = None
    if due is not None:
        details = {
            "due_medicine_name": due.schedule.medicine.name,
            "due_slot_number": due.schedule.slot.slot_number,
        }
    return create_notification(
        db,
        key=f"wrong_slot:{snapshot_id}:{slot.slot_number}",
        user_id=user_id,
        type="wrong_slot",
        medicine_name=slot.medicine.name if slot.medicine else None,
        slot_number=slot.slot_number,
        scheduled_at=due.scheduled_at if due is not None else None,
        details=details,
    )


def notify_strip_unreadable(db: Session, *, snapshot_id: uuid.UUID, dose: DoseLog) -> bool:
    """`strip_unreadable` for the patient: the camera couldn't count the strip of a due dose (usually
    it lies bubbles down)."""
    details = _dose_details(dose)
    return create_notification(
        db,
        key=f"strip_unreadable:{snapshot_id}:{details['slot_number']}",
        user_id=dose.schedule.medicine.user_id,
        type="strip_unreadable",
        **details,
    )


def notify_low_supply(db: Session, slot: Slot, now: datetime | None = None) -> bool:
    """`low_supply` for the bottle owner when pills_remaining <= their low_supply_pills (default 5).

    At most one per slot per owner-local day, and none once a strip reminder (notify_new_strip) was sent
    today or yesterday; one sent earlier the same day stays. Call after the slot's pills_remaining changed.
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
    strip_keys = [_strip_key(slot, day), _strip_key(slot, day - timedelta(days=1))]
    if db.scalar(select(exists().where(Notification.id.in_(strip_keys)))):
        return False
    return create_notification(
        db,
        key=f"low_supply:{slot.id}:{day.isoformat()}",
        user_id=owner_id,
        type="low_supply",
        medicine_name=slot.medicine.name,
        slot_number=slot.slot_number,
    )


def _strip_key(slot: Slot, day: date) -> str:
    return f"low_supply:strip:{slot.id}:{day.isoformat()}"


def notify_new_strip(db: Session, slot: Slot, pills_seen: int, now: datetime | None = None) -> bool:
    """`low_supply` asking the bottle owner to add a new strip: the camera saw `pills_seen` (0 or 1) pills
    in `slot`. Only while a schedule of the slot's medicine still runs; at most one per slot per
    owner-local day."""
    owner_id = slot.device.owner_id
    if slot.medicine_id is None or owner_id is None:
        return False
    day = timeutil.local_today(db.scalar(select(User.timezone).where(User.id == owner_id)), now)
    running = exists().where(
        Schedule.slot_id == slot.id,
        Schedule.medicine_id == slot.medicine_id,
        Schedule.is_active,
        Schedule.end_date.is_(None) | (Schedule.end_date >= day),
    )
    if not db.scalar(select(running)):
        return False
    return create_notification(
        db,
        key=_strip_key(slot, day),
        user_id=owner_id,
        type="low_supply",
        medicine_name=slot.medicine.name,
        slot_number=slot.slot_number,
        details={"reason": STRIP_REASONS[pills_seen], "pills_seen": pills_seen},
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


# ---------------------------------------------------------------- texts


def describe(
    type: str,
    medicine_name: str | None,
    slot_number: int | None,
    patient_id: uuid.UUID | None = None,
    details: dict | None = None,
) -> str:
    """The sentence the app shows for a notification. Caregiver copies (patient_id set) say
    "Your patient"; the app may swap in the patient's name. `details` adds facts some types use
    (wrong_slot: the medicine due instead; low_supply: why the camera asks for a new strip)."""
    medicine = medicine_name or "your medicine"
    in_slot = f" in slot {slot_number}" if slot_number is not None else ""
    from_slot = f" from slot {slot_number}" if slot_number is not None else ""
    extra = details or {}
    if type == "caregiver_invite":
        who = extra.get("patient_name") or "A patient"
        return f"{who} asked you to be their caregiver. Accept or decline."
    if type == "caregiver_accepted":
        who = extra.get("caregiver_name") or "Your caregiver"
        return f"{who} accepted your invite and can now see your doses."
    if type == "possible_double_dose" and patient_id is not None:
        return f"Your patient may have taken a double dose of {medicine}."
    if type == "low_supply" and extra.get("reason") == "strip_empty":
        return f"Slot {slot_number} looks empty. Please check it and add a new strip of {medicine}."
    if type == "low_supply" and extra.get("reason") == "strip_last_pill":
        return (
            f"Slot {slot_number} looks like it has only one pill left. "
            f"Please check it and add a new strip of {medicine} soon."
        )
    due = details or {}
    if type == "wrong_slot" and due.get("due_medicine_name") and due.get("due_slot_number") is not None:
        return (
            f"You took {medicine}{from_slot}, but {due['due_medicine_name']} "
            f"in slot {due['due_slot_number']} is due."
        )
    texts = {
        "dose_due": f"It's time to take {medicine}{in_slot}.",
        "dose_missed": (
            f"You missed {medicine}. Don't take a double dose to make up for it. "
            "Check the leaflet or ask your pharmacist what to do."
        ),
        "caregiver_missed": f"Your patient missed {medicine}.",
        "low_supply": f"{medicine} is running low{in_slot}. Refill soon.",
        "device_offline": "Your MediCue bottle is offline. Check its power and Wi-Fi.",
        "dose_unconfirmed": f"Did you take your {medicine}? Tap to confirm.",
        "wrong_slot": f"You took {medicine}{from_slot}, but it isn't due now. Check which medicine is due.",
        "strip_unreadable": f"Turn the {medicine} strip{in_slot} bubbles up, then close the drawer.",
        "possible_double_dose": (
            f"More {medicine} than one dose left the bottle. "
            "If you took extra, call your doctor or pharmacist."
        ),
    }
    return texts.get(type, "New notification.")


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


def mark_key_read(db: Session, key: str) -> None:
    """Mark the notification `key` read if it exists and is unread (e.g. once the question it asks is
    answered)."""
    db.execute(
        update(Notification)
        .where(Notification.id == key, Notification.read_at.is_(None))
        .values(read_at=timeutil.utcnow())
    )


def mark_all_read(db: Session, user_id: uuid.UUID) -> int:
    """Mark every unread notification of the user read. Returns how many changed."""
    result = db.execute(
        update(Notification)
        .where(Notification.user_id == user_id, Notification.read_at.is_(None))
        .values(read_at=timeutil.utcnow())
    )
    return result.rowcount
