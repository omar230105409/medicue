"""Drawer photos -> pill counts -> dose decisions (docs/CAMERA_VISION_PLAN.md). Runs in the worker.

After the drawer closes the bottle uploads one photo (a queued DeviceSnapshot). `classify_queued`
reads it with computer_vision.runtime, stores one CameraReading per slot and compares each slot with its
previous count: removed = previous pills_left - new pills_left. A reading is unreadable when pills_left
is None or confidence < camera_confidence_min; a slot's first reading is only a baseline.

A dose is "due" in a slot when its window contains the drawer opening before the photo (or, without
one, the photo's captured_at). With CAMERA_MODE=on:

1. due, removed == dose, readable           -> taken/late, verified_by camera; event pill_removed
2. due, 0 < removed < dose, or == dose with
   low confidence                           -> taken + needs_confirmation + dose_unconfirmed
3. due, removed == 0 (strip only turned)    -> dose stays pending; event intake_not_seen
4. removed > 0 from a slot with no dose due -> wrong_slot; event pill_removed without a match
5. due, dose < removed <= 2 x dose          -> taken + possible_double_dose (patient + caregivers);
   more than 2 x dose at once is implausible (a miscount, e.g. a photo the model has never seen the
   like of) and is treated as unreadable (rule 7)
6. pills_left went up                       -> refill: no dose change
7. due, unreadable                          -> event strip_unreadable + notification; the slot falls
                                               back to the drawer rule (so does a first reading)
8. photo not aligned / processing failed 3x / camera not usable / no result in time -> camera_error and
   the drawer rule for the whole opening (event_service.decide_by_drawer)

Every readable reading sets slot.pills_remaining to the count (low-supply alerts use it). With
CAMERA_MODE=shadow the drawer rule already decided at drawer_opened; readings and camera events are
still stored (matched_dose_id null) so the team can compare, but doses and counts don't change and the
only notification is the new-strip reminder. A camera_error event (no slot) at an opening's time marks an
opening the drawer rule decided (event_service.mark_decided, written at drawer_opened in every mode where
the camera doesn't decide).

New-strip reminder (CAMERA_STRIP_REMINDER, shadow and on): a readable count of 0 or 1 asks the patient to
add a new strip (notification_service.notify_new_strip). One photo alone can be a miscount, so the
previous readable count must agree: also 0 or 1, or at most MAX_PLAUSIBLE_DOSES doses more. Unreadable
photos in between are skipped. A first reading or a bigger drop waits for the next photo. It never changes
a dose or a count.

The worker claims photos in their own committed transaction (claim_queued: processing, attempts + 1),
then reads them (process_claimed). Photos whose worker died stay 'processing' and are reclaimed after
STUCK_AFTER (reclaim_stuck).
"""

import logging
import uuid
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path

from sqlalchemy import Select, exists, select, true
from sqlalchemy.orm import Session, aliased

from app import storage
from app.config import settings
from app.core.timeutil import utcnow
from app.exceptions import Conflict
from app.models import CameraReading, Device, DeviceSnapshot, DoseLog, ScheduleEvent, Slot
from app.services import dose_service, event_service, notification_service

logger = logging.getLogger(__name__)

MAX_ATTEMPTS = 3
BATCH_SIZE = 5
STUCK_AFTER = timedelta(minutes=5)  # a photo 'processing' this long lost its worker (a read takes seconds)
STUCK_ERROR = "the worker stopped while reading this photo"
MAX_PLAUSIBLE_DOSES = 2  # more pills gone than this many doses at once: treat the count as a miscount
OPENING_LOOKBACK = timedelta(minutes=30)  # the drawer opening a photo belongs to is at most this old
FALLBACK_LOOKBACK = event_service.MAX_AGE  # openings synced late from an offline bottle still count


# ---------------------------------------------------------------- computer vision (worker only)


def slot_positions(device: Device) -> object | None:
    """The slot positions the owner marked for this bottle (computer_vision SlotPositions), or None."""
    from computer_vision.runtime.types import SlotPositions

    return SlotPositions.from_json(device.slot_positions)


def read_photo(jpeg: bytes, hardware_version: str, counter: object, positions: object | None = None):
    """computer_vision.runtime.read_photo, imported on first use: it needs numpy/OpenCV, which only the
    worker installs (requirements-vision.txt)."""
    from computer_vision import runtime

    return runtime.read_photo(jpeg, hardware_version, counter, positions)


def get_counter(name: str, model_path: Path | None) -> object:
    from computer_vision import runtime

    return runtime.get_counter(name, model_path)


_counters: dict[tuple[str, Path | None], object] = {}


def _counter() -> object:
    """The pocket counter for the current settings, loaded once per worker (the ONNX model is big)."""
    key = (settings.vision_counter, settings.vision_model_path)
    if key not in _counters:
        _counters[key] = get_counter(*key)
    return _counters[key]


# ---------------------------------------------------------------- lookups


def _opening_before(db: Session, snapshot: DeviceSnapshot) -> ScheduleEvent | None:
    """The latest drawer_opened of the bottle at most OPENING_LOOKBACK before the photo."""
    return db.scalar(
        select(ScheduleEvent)
        .where(
            ScheduleEvent.device_id == snapshot.device_id,
            ScheduleEvent.type == "drawer_opened",
            ScheduleEvent.occurred_at <= snapshot.captured_at,
            ScheduleEvent.occurred_at >= snapshot.captured_at - OPENING_LOOKBACK,
        )
        .order_by(ScheduleEvent.occurred_at.desc())
        .limit(1)
    )


def _decided_by_drawer(db: Session, device_id: uuid.UUID, at: datetime) -> bool:
    """The drawer rule already decided the opening at `at` (its camera_error marker exists)."""
    return db.scalar(
        select(
            exists().where(
                ScheduleEvent.device_id == device_id,
                ScheduleEvent.slot_number.is_(None),
                ScheduleEvent.type == "camera_error",
                ScheduleEvent.occurred_at == at,
            )
        )
    )


def _superseded(db: Session, snapshot: DeviceSnapshot) -> bool:
    """A later photo of the bottle was already read: this one arrived out of order and its removals are
    already counted in the later one."""
    return db.scalar(
        select(
            exists().where(
                DeviceSnapshot.device_id == snapshot.device_id,
                DeviceSnapshot.trigger == "drawer_closed",
                DeviceSnapshot.status == "done",
                DeviceSnapshot.captured_at > snapshot.captured_at,
            )
        )
    )


def _previous_count(
    db: Session, snapshot: DeviceSnapshot, slot_number: int, min_confidence: float = 0
) -> int | None:
    """pills_left of the slot's latest earlier reading that had a count (at least this sure), read with the
    same slot positions. After the owner marked the slots again, "slot 1" can be another slot, so older
    counts don't compare."""
    set_at = (snapshot.device.slot_positions or {}).get("set_at")
    return db.scalar(
        select(CameraReading.pills_left)
        .join(DeviceSnapshot, DeviceSnapshot.id == CameraReading.snapshot_id)
        .where(
            CameraReading.device_id == snapshot.device_id,
            CameraReading.slot_number == slot_number,
            CameraReading.pills_left.is_not(None),
            CameraReading.confidence >= min_confidence,
            CameraReading.snapshot_id != snapshot.id,
            DeviceSnapshot.captured_at < snapshot.captured_at,
            CameraReading.created_at >= datetime.fromisoformat(set_at) if set_at else true(),
        )
        .order_by(DeviceSnapshot.captured_at.desc())
        .limit(1)
    )


def _due_dose(db: Session, slot: Slot, moments: list[datetime]) -> tuple[DoseLog | None, datetime]:
    """The dose of `slot` whose window contains the first of `moments` that has one. Any status, so a
    dose already taken in the app is not mistaken for 'no dose due'."""
    for moment in moments:
        dose = dose_service.find_dose_for_removal(db, slot.id, moment, any_status=True)
        if dose is not None:
            return dose, moment
    return None, moments[0]


# ---------------------------------------------------------------- one photo


def camera_error(db: Session, snapshot: DeviceSnapshot, reason: str) -> None:
    """No usable result for this photo: a camera_error event at the opening and, with CAMERA_MODE=on,
    the drawer rule for that opening (once: the event is the marker)."""
    snapshot.last_error = reason[:500]
    if settings.camera_mode == "off":
        return
    opening = _opening_before(db, snapshot)
    at = opening.occurred_at if opening is not None else snapshot.captured_at
    marker = event_service.mark_decided(db, snapshot.device_id, at)
    if marker is None or settings.camera_mode != "on" or snapshot.device.owner_id is None:
        return
    if opening is not None:
        event_service.apply_drawer_rule(db, snapshot.device, opening)
    else:
        event_service.decide_by_drawer(db, event_service.due_doses(db, snapshot.device, at))


def _finish(snapshot: DeviceSnapshot, status: str = "done") -> None:
    snapshot.status = status
    snapshot.processed_at = utcnow()


def process_snapshot(db: Session, snapshot: DeviceSnapshot) -> None:
    """Read one drawer photo and apply the camera rules (module docstring). Sets the snapshot's final
    status. Raises when the photo can't be fetched or read (the caller retries)."""
    device = snapshot.device
    if snapshot.trigger != "drawer_closed":
        _finish(snapshot)  # data-collection photos are for training, not doses
        return
    if not event_service.camera_usable(device):
        _finish(snapshot, "failed")
        camera_error(db, snapshot, "camera not usable (mode off, camera disabled or no photo consent)")
        return

    try:
        jpeg = storage.get_storage().get(snapshot.storage_key)
    except storage.ObjectNotFound:  # deleted (consent withdrawn, retention): retrying can't help
        _finish(snapshot, "failed")
        camera_error(db, snapshot, "photo missing from storage")
        return
    photo = read_photo(jpeg, device.hardware_version, _counter(), slot_positions(device))
    if not photo.aligned:
        _finish(snapshot)
        camera_error(db, snapshot, photo.error or "photo not aligned")
        return

    opening = _opening_before(db, snapshot)
    moments = [opening.occurred_at, snapshot.captured_at] if opening is not None else [snapshot.captured_at]
    current = device.owner_id is not None and not _superseded(db, snapshot)
    live = current and settings.camera_mode == "on"
    decide = live and not _decided_by_drawer(db, device.id, moments[0])
    remind = current and settings.camera_strip_reminder
    _apply_readings(db, snapshot, photo, moments, decide=decide, count=live, remind=remind)
    _finish(snapshot)


@dataclass
class _SlotResult:
    """One slot of one photo, with what is needed to decide it."""

    row: CameraReading
    slot: Slot
    previous: int | None  # the slot's last known count; None for a first reading
    dose: DoseLog | None  # the dose due in the slot (any status)
    moment: datetime  # when the dose was found due (the drawer opening or the photo)

    @property
    def readable(self) -> bool:
        return self.row.pills_left is not None and self.row.confidence >= settings.camera_confidence_min

    @property
    def removed(self) -> int | None:
        if self.row.pills_left is None or self.previous is None:
            return None
        return self.previous - self.row.pills_left


def _apply_readings(
    db: Session,
    snapshot: DeviceSnapshot,
    photo,
    moments: list[datetime],
    *,
    decide: bool,
    count: bool,
    remind: bool,
) -> None:
    """Store the readings and their events; with `decide` change doses and notify, with `count` set the
    slots' pill counts, with `remind` ask for new strips."""
    slots = {slot.slot_number: slot for slot in snapshot.device.slots}
    rows = [
        CameraReading(
            snapshot_id=snapshot.id,
            device_id=snapshot.device_id,
            slot_number=reading.slot_number,
            pills_left=reading.pills_left,
            pockets_used=reading.pockets_used,
            strip_side=reading.strip_side,
            confidence=reading.confidence,
            model_version=photo.model_version,
        )
        for reading in photo.slots
    ]
    db.add_all(rows)
    db.flush()

    results = []
    for row in rows:
        slot = slots.get(row.slot_number)
        if slot is None:
            continue  # the layout has more slots than this bottle
        dose, moment = _due_dose(db, slot, moments)
        results.append(_SlotResult(row, slot, _previous_count(db, snapshot, row.slot_number), dose, moment))
    # Doses still due after this photo (for naming them in a wrong-slot warning). A slot that lost pills in
    # this same photo is being taken now, so it doesn't count as "due elsewhere".
    due = {
        result.slot.slot_number: result.dose
        for result in results
        if result.dose is not None
        and result.dose.status in dose_service.OPEN_STATUSES
        and not (result.removed is not None and result.removed > 0)
    }

    fallback = [
        (result.dose, result.moment)
        for result in results
        if _decide_slot(db, snapshot, result, due, decide=decide)
    ]
    if fallback:
        event_service.decide_by_drawer(db, fallback)
    if remind:  # before the counts: notify_low_supply stays quiet for a slot reminded here
        for result in results:
            if _needs_new_strip(db, snapshot, result):
                notification_service.notify_new_strip(db, result.slot, result.row.pills_left)
    if count:
        for result in results:
            if result.readable:
                result.slot.pills_remaining = result.row.pills_left
                db.flush()
                notification_service.notify_low_supply(db, result.slot)


def _needs_new_strip(db: Session, snapshot: DeviceSnapshot, result: _SlotResult) -> bool:
    """At most one pill left, and the previous readable count makes that believable (module docstring).
    result.previous can be an unreadable count, so it can't confirm this one."""
    if result.slot.medicine is None or not result.readable or result.row.pills_left > 1:
        return False
    previous = _previous_count(db, snapshot, result.slot.slot_number, settings.camera_confidence_min)
    if previous is None:
        return False
    per_dose = result.slot.medicine.pills_amount_taken
    return previous <= 1 or previous - result.row.pills_left <= MAX_PLAUSIBLE_DOSES * per_dose


def _event_writer(
    db: Session, snapshot: DeviceSnapshot, result: _SlotResult
) -> Callable[[str, DoseLog | None], None]:
    """Writes this slot's camera events: at the photo's time, with the reading and the due schedule."""

    def write(type: str, matched: DoseLog | None = None) -> None:
        event_service.record_event(
            db,
            snapshot.device_id,
            type,
            snapshot.captured_at,
            result.slot.slot_number,
            matched_dose_id=matched.id if matched is not None else None,
            schedule_id=result.dose.schedule_id if result.dose is not None else None,
            confidence=result.row.confidence,
            pills_seen=result.row.pills_left,
            reading_id=result.row.id,
        )

    return write


def _decide_slot(
    db: Session, snapshot: DeviceSnapshot, result: _SlotResult, due: dict[int, DoseLog], *, decide: bool
) -> bool:
    """Apply rules 1-7 to one slot (`due`: the open dose of each slot that has one). True when the slot
    falls back to the drawer rule."""
    event = _event_writer(db, snapshot, result)
    dose, removed, confident = result.dose, result.removed, result.readable
    is_open = dose is not None and dose.status in dose_service.OPEN_STATUSES
    open_dose = dose if decide and is_open else None

    if removed is not None and removed < 0:
        return False  # rule 6: a new strip; only the count changes
    if dose is None:
        if removed is not None and removed > 0 and confident:  # rule 4
            event("pill_removed")
            if decide:
                # Name the dose due elsewhere ("... but Glucophage in slot 1 is due"); several: the earliest.
                elsewhere = [(dose.scheduled_at, number, dose) for number, dose in due.items()]
                earliest = min(elsewhere, key=lambda item: item[:2], default=None)
                notification_service.notify_wrong_slot(
                    db,
                    snapshot_id=snapshot.id,
                    slot=result.slot,
                    user_id=snapshot.device.owner_id,
                    due=earliest[2] if earliest is not None else None,
                )
        return False
    if removed is None and result.row.pills_left is not None:
        return open_dose is not None  # a first reading is only a baseline: the drawer rule decides

    per_dose = dose.schedule.medicine.pills_amount_taken
    implausible = removed is not None and removed > MAX_PLAUSIBLE_DOSES * per_dose
    if removed is None or implausible or (not confident and (removed == 0 or removed > per_dose)):
        # Rule 7: no count, a low-confidence count that would mean "nothing taken" or "too much", or a
        # drop no patient takes in one go (more likely the model miscounted than a real overdose).
        event("strip_unreadable")
        if open_dose is None:
            return False
        notification_service.notify_strip_unreadable(db, snapshot_id=snapshot.id, dose=open_dose)
        return True
    if removed == 0:  # rule 3
        event("intake_not_seen")
    elif removed < per_dose or not confident:  # rule 2
        event("pill_removed", _take(db, open_dose, result.moment, result.row.confidence, unsure=True))
    elif removed == per_dose:  # rule 1
        event("pill_removed", _take(db, open_dose, result.moment, result.row.confidence))
    else:  # rule 5
        matched = _take(db, open_dose, result.moment, result.row.confidence)
        if matched is not None:
            notification_service.notify_possible_double_dose(db, matched)
        event("pill_removed", matched)
    return False


def _take(
    db: Session, dose: DoseLog | None, at: datetime, confidence: float, *, unsure: bool = False
) -> DoseLog | None:
    """Record a camera-verified take (rules 1, 2, 5); None when there is nothing to record."""
    if dose is None:
        return None
    try:
        dose_service.mark_taken(
            db,
            dose,
            taken_at=at,
            source="device",
            verified_by="camera",
            confidence=confidence,
            needs_confirmation=unsure,
            count_pills=False,
        )
    except Conflict:
        return None
    if unsure:
        notification_service.notify_dose_unconfirmed(db, dose)
    return dose


# ---------------------------------------------------------------- worker entry points


def _claimable() -> Select:
    """Queued photos, at most one per bottle (its oldest), so a bottle's photos are read in order. A photo
    another worker is reading ('processing', committed at claim time) holds back the bottle's later ones."""
    earlier = aliased(DeviceSnapshot)
    return (
        select(DeviceSnapshot)
        .where(
            DeviceSnapshot.status == "queued",
            ~exists().where(
                earlier.device_id == DeviceSnapshot.device_id,
                earlier.status.in_(("queued", "processing")),
                (earlier.captured_at < DeviceSnapshot.captured_at)
                | ((earlier.captured_at == DeviceSnapshot.captured_at) & (earlier.id < DeviceSnapshot.id)),
            ),
        )
        .order_by(DeviceSnapshot.received_at, DeviceSnapshot.id)
        .limit(BATCH_SIZE)
        .with_for_update(of=DeviceSnapshot, skip_locked=True)
        .execution_options(populate_existing=True)  # the locked row's status, not a stale cached one
    )


def _give_up(db: Session, snapshot: DeviceSnapshot, reason: str) -> None:
    """A photo failed MAX_ATTEMPTS times: failed, then camera_error -> drawer rule. A failure here is
    logged, not raised, so one bad photo can't block the queue."""
    _finish(snapshot, "failed")
    try:
        with db.begin_nested():
            camera_error(db, snapshot, reason)
    except Exception:
        logger.exception("snapshot %s: camera_error fallback failed", snapshot.id)
    snapshot.last_error = reason[:500]


def reclaim_stuck(db: Session, now: datetime | None = None) -> int:
    """Photos left 'processing' for more than STUCK_AFTER: their worker died while reading them (the
    attempt was already counted at claim time). Back to queued, or after MAX_ATTEMPTS failed ->
    camera_error -> drawer rule, like a third failed read. Rows a live worker has locked are skipped;
    'deleted' rows are never touched. Returns how many were reclaimed."""
    cutoff = (now or utcnow()) - STUCK_AFTER
    stuck = db.scalars(
        select(DeviceSnapshot)
        .where(
            DeviceSnapshot.status == "processing",
            DeviceSnapshot.claimed_at.is_(None) | (DeviceSnapshot.claimed_at < cutoff),
        )
        .order_by(DeviceSnapshot.captured_at, DeviceSnapshot.id)
        .with_for_update(skip_locked=True)
        .execution_options(populate_existing=True)
    ).all()
    for snapshot in stuck:
        logger.warning("snapshot %s: stuck in processing after attempt %d", snapshot.id, snapshot.attempts)
        if snapshot.attempts >= MAX_ATTEMPTS:
            _give_up(db, snapshot, STUCK_ERROR)
        else:
            snapshot.status = "queued"
            snapshot.last_error = STUCK_ERROR
    db.flush()
    return len(stuck)


def claim_queued(db: Session, now: datetime | None = None) -> list[uuid.UUID]:
    """Reclaim stuck photos, then mark a small batch of queued photos 'processing' (attempts + 1,
    claimed_at). The caller commits this before reading them (process_claimed), so a worker that dies
    while reading still used up an attempt and a photo that kills the worker can't be retried forever.
    Returns the claimed ids."""
    now = now or utcnow()
    reclaim_stuck(db, now)
    # Postgres re-checks the WHERE once a row is locked, so a photo marked 'deleted' meanwhile (consent
    # withdrawn, retention purge) is never claimed or brought back.
    snapshots = list(db.scalars(_claimable()))
    for snapshot in snapshots:
        snapshot.status = "processing"
        snapshot.attempts += 1
        snapshot.claimed_at = now
    db.flush()
    return [snapshot.id for snapshot in snapshots]


def process_claimed(db: Session, snapshot_ids: list[uuid.UUID]) -> int:
    """Read claimed photos, each in a savepoint. On an error a photo goes back to queued with last_error,
    or after MAX_ATTEMPTS to failed (camera_error -> drawer rule). Photos no longer 'processing' (deleted
    meanwhile, or reclaimed and read by another worker) are skipped. Returns how many were handled."""
    if not snapshot_ids:
        return 0
    # Locked until the caller commits: the retention purge and reclaim_stuck wait for (or skip) them.
    snapshots = db.scalars(
        select(DeviceSnapshot)
        .where(DeviceSnapshot.id.in_(snapshot_ids), DeviceSnapshot.status == "processing")
        .order_by(DeviceSnapshot.received_at, DeviceSnapshot.id)
        .with_for_update()
        .execution_options(populate_existing=True)
    ).all()
    for snapshot in snapshots:
        try:
            with db.begin_nested():
                process_snapshot(db, snapshot)
        except Exception as exc:
            logger.exception("snapshot %s: attempt %d failed", snapshot.id, snapshot.attempts)
            reason = f"{type(exc).__name__}: {exc}"
            if snapshot.attempts >= MAX_ATTEMPTS:
                _give_up(db, snapshot, reason)
            else:
                snapshot.status = "queued"
                snapshot.last_error = reason[:500]
        db.flush()
    return len(snapshots)


def classify_queued(db: Session) -> int:
    """Claim and read a batch in the caller's transaction (tests, scripts). The worker job commits the
    claim first (jobs.classify_snapshots_job). Returns how many photos were handled."""
    return process_claimed(db, claim_queued(db))


def apply_drawer_fallback(db: Session, now: datetime | None = None) -> int:
    """CAMERA_MODE=on: drawer openings older than camera_result_timeout_minutes with no camera result
    (no photo read since, no camera_error marker) are decided by the drawer rule. Returns how many.

    Openings the drawer rule decided when they arrived (CAMERA_MODE off/shadow, camera unusable, unpaired
    bottle) carry the marker, so switching to on never decides them again."""
    if settings.camera_mode != "on":
        return 0
    now = now or utcnow()
    cutoff = now - timedelta(minutes=settings.camera_result_timeout_minutes)
    marker = aliased(ScheduleEvent)
    openings = db.scalars(
        select(ScheduleEvent)
        .join(Device, Device.id == ScheduleEvent.device_id)
        .where(
            ScheduleEvent.type == "drawer_opened",
            ScheduleEvent.occurred_at <= cutoff,
            ScheduleEvent.occurred_at >= now - FALLBACK_LOOKBACK,
            Device.owner_id.is_not(None),
            ~exists().where(
                marker.device_id == ScheduleEvent.device_id,
                marker.slot_number.is_(None),
                marker.type == "camera_error",
                marker.occurred_at == ScheduleEvent.occurred_at,
            ),
            ~exists().where(
                DeviceSnapshot.device_id == ScheduleEvent.device_id,
                DeviceSnapshot.trigger == "drawer_closed",
                DeviceSnapshot.status == "done",
                DeviceSnapshot.captured_at >= ScheduleEvent.occurred_at,
            ),
        )
        .order_by(ScheduleEvent.occurred_at, ScheduleEvent.id)
    ).all()
    for opening in openings:
        event_service.mark_decided(db, opening.device_id, opening.occurred_at)
        event_service.apply_drawer_rule(db, opening.device, opening)
    return len(openings)
