"""Bottle photos: accepting uploads, deleting them on time, and short-lived links for the patient.

Photos are health data (Law 151/2020): the camera works only with the owner's photo consent, photos
are deleted after SNAPSHOT_RETENTION_DAYS, withdrawing consent or deleting the account deletes them,
and only the patient can view them. The JPEG lives in storage (app/storage.py), never in Postgres.
"""

import hashlib
import logging
import uuid
from datetime import UTC, datetime, timedelta
from typing import BinaryIO

from sqlalchemy import Select, func, or_, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, selectinload

from app.config import settings
from app.core.timeutil import utcnow
from app.exceptions import AppError, BadRequest, Conflict, NotFound
from app.models import CameraReading, Device, DeviceSnapshot, DoseLog, ScheduleEvent, User
from app.schemas.camera import DosePhotoOut, PhotoReadingOut
from app.services import dose_service, event_service
from app.storage import LocalStorage, StorageError, get_storage, read_file_token

logger = logging.getLogger(__name__)

JPEG_MAGIC = b"\xff\xd8\xff"
# The bottle takes its photo a few seconds after CONFIRM; later ones belong to something else.
PHOTO_AFTER_PRESS = timedelta(minutes=5)


class SnapshotTooLarge(AppError):
    status_code = 413
    code = "SNAPSHOT_TOO_LARGE"


class NotAJpeg(AppError):
    status_code = 415
    code = "NOT_A_JPEG"


class StorageUnavailable(AppError):
    status_code = 503
    code = "STORAGE_UNAVAILABLE"


class DuplicateSnapshot(Conflict):
    """Carries the stored snapshot's id (sent in the error body) so the bottle stops retrying."""

    code = "DUPLICATE_SNAPSHOT"

    def __init__(self, snapshot_id: uuid.UUID):
        super().__init__("This photo was already received.")
        self.extra = {"snapshot_id": str(snapshot_id)}


# ---------------------------------------------------------------- may the camera work?


def camera_active(device: Device) -> bool:
    """Whether the bottle should take photos: camera mode not off, camera switched on, owner consented.
    Same rule the worker uses before reading a photo."""
    return event_service.camera_usable(device)


def require_camera(device: Device) -> None:
    if settings.camera_mode == "off":
        raise Conflict("The camera is turned off on the server.", code="CAMERA_OFF")
    if not device.camera_enabled:
        raise Conflict("The camera is switched off for this bottle.", code="CAMERA_DISABLED")
    if device.owner is None:
        raise Conflict("This bottle is not paired with an account.", code="DEVICE_NOT_PAIRED")
    if device.owner.photo_consent_at is None:
        raise Conflict("The bottle's owner has not allowed photos.", code="PHOTO_CONSENT_MISSING")


# ---------------------------------------------------------------- upload


def storage_key(device_id: uuid.UUID, captured_at: datetime, capture_id: str) -> str:
    """'<device_id>/YYYY/MM/DD/<capture_id>.jpg', dated in UTC."""
    return f"{device_id}/{captured_at.astimezone(UTC):%Y/%m/%d}/{capture_id}.jpg"


def _existing_id(db: Session, device_id: uuid.UUID, capture_id: str) -> uuid.UUID | None:
    return db.scalar(
        select(DeviceSnapshot.id).where(
            DeviceSnapshot.device_id == device_id, DeviceSnapshot.capture_id == capture_id
        )
    )


def save_snapshot(
    db: Session,
    device: Device,
    *,
    capture_id: str,
    captured_at: datetime,
    trigger: str,
    image: BinaryIO,
) -> DeviceSnapshot:
    """Store the photo and queue it for the vision worker. The caller commits.

    Reads at most snapshot_max_bytes + 1 bytes. If storage fails, no row is left behind.
    """
    require_camera(device)
    existing = _existing_id(db, device.id, capture_id)
    if existing is not None:
        raise DuplicateSnapshot(existing)
    if captured_at > utcnow() + event_service.MAX_FUTURE:
        raise BadRequest("captured_at is in the future; sync the clock.", code="CAPTURED_AT_IN_FUTURE")

    limit = settings.snapshot_max_bytes
    data = image.read(limit + 1)
    if len(data) > limit:
        raise SnapshotTooLarge(f"The photo is larger than {limit} bytes.")
    if not data.startswith(JPEG_MAGIC):
        raise NotAJpeg("The photo must be a JPEG.")

    snapshot = DeviceSnapshot(
        device_id=device.id,
        user_id=device.owner_id,
        capture_id=capture_id,
        captured_at=captured_at,
        trigger=trigger,
        storage_key=storage_key(device.id, captured_at, capture_id),
        size_bytes=len(data),
        sha256=hashlib.sha256(data).hexdigest(),
        status="queued",
    )
    try:
        # The row is inserted first (it holds the unique (device, capture_id) slot), then the bytes are
        # stored; any failure rolls the savepoint back, so a row never points at a missing photo. If the
        # caller's commit fails after the upload, the photo is left without a row; the bottle's resend
        # overwrites it (storage put replaces an existing key).
        with db.begin_nested():
            db.add(snapshot)
            db.flush()
            get_storage().put(snapshot.storage_key, data, "image/jpeg")
    except IntegrityError:
        existing = _existing_id(db, device.id, capture_id)  # a parallel upload of the same capture won
        if existing is None:  # pragma: no cover - another constraint failed; the schema prevents it
            raise
        raise DuplicateSnapshot(existing) from None
    except (StorageError, OSError) as exc:
        logger.exception("storing snapshot %s of device %s failed", capture_id, device.id)
        raise StorageUnavailable("Photo storage is unavailable. Try again later.") from exc
    return snapshot


# ---------------------------------------------------------------- deletion


def _delete_and_mark(db: Session, query: Select, now: datetime) -> tuple[int, int]:
    """Delete each snapshot's photo from storage and mark the row deleted (its readings stay).

    A storage failure is logged and that snapshot is left as it was, so a later run retries it.
    Returns (deleted, failed). Storage is only touched when there is something to delete.
    """
    snapshots = list(db.scalars(query))
    if not snapshots:
        return 0, 0
    try:
        storage = get_storage()
    except Exception:
        logger.exception("photo storage is not available; %d photo(s) not deleted", len(snapshots))
        return 0, len(snapshots)
    deleted = 0
    for snapshot in snapshots:
        try:
            storage.delete(snapshot.storage_key)
        except Exception:
            logger.exception("deleting photo %s failed; will retry", snapshot.storage_key)
            continue
        snapshot.status = "deleted"
        snapshot.deleted_at = now
        deleted += 1
    db.flush()
    return deleted, len(snapshots) - deleted


def purge_old_snapshots(db: Session, now: datetime | None = None) -> int:
    """Retention job: delete photos captured more than snapshot_retention_days ago. The caller commits.

    captured_at is the bottle's clock and can be wrong, so received_at (the server's clock) counts too:
    no photo is kept longer than the retention period after it arrived.
    """
    now = now or utcnow()
    cutoff = now - timedelta(days=settings.snapshot_retention_days)
    query = select(DeviceSnapshot).where(
        or_(DeviceSnapshot.captured_at < cutoff, DeviceSnapshot.received_at < cutoff),
        DeviceSnapshot.status != "deleted",
    )
    return _delete_and_mark(db, query, now)[0]


def delete_user_snapshots(
    db: Session, user_id: uuid.UUID, now: datetime | None = None, *, strict: bool = False
) -> int:
    """Delete every stored photo of this user (consent withdrawn, account deleted). The caller commits.

    strict=True (account deletion) raises StorageUnavailable if any photo could not be deleted: the rows
    would disappear with the account and leave the photos behind for good. Otherwise the rows stay and
    the retention job deletes the photos later.
    """
    query = select(DeviceSnapshot).where(
        DeviceSnapshot.user_id == user_id, DeviceSnapshot.status != "deleted"
    )
    deleted, failed = _delete_and_mark(db, query, now or utcnow())
    if strict and failed:
        raise StorageUnavailable(
            "Your photos could not be deleted right now, so the account was not deleted. "
            "Try again in a minute."
        )
    return deleted


# ---------------------------------------------------------------- viewing


def _absolute(url: str, base_url: str) -> str:
    return f"{base_url.rstrip('/')}{url}" if url.startswith("/") else url


def photo_link(snapshot: DeviceSnapshot, base_url: str = "") -> tuple[str, datetime]:
    """A short-lived link to the photo, and when it stops working."""
    seconds = settings.snapshot_signed_url_seconds
    expires_at = utcnow() + timedelta(seconds=seconds)
    try:
        url = get_storage().signed_url(snapshot.storage_key, seconds)
    except StorageError as exc:
        logger.exception("signing photo %s failed", snapshot.storage_key)
        raise StorageUnavailable("Photo storage is unavailable. Try again later.") from exc
    return _absolute(url, base_url), expires_at


def _photo_after_press(db: Session, dose: DoseLog) -> uuid.UUID | None:
    """The photo the bottle took when CONFIRM recorded this dose. With CAMERA_MODE=shadow the camera matches
    no doses, so this is the only link. A photo after the next press shows a later moment and is not used."""
    if dose.source != "device" or dose.taken_at is None:
        return None
    device_id = dose.schedule.slot.device_id
    next_press = db.scalar(
        select(func.min(ScheduleEvent.occurred_at)).where(
            ScheduleEvent.device_id == device_id,
            ScheduleEvent.type == "drawer_opened",
            ScheduleEvent.occurred_at > dose.taken_at,
        )
    )
    end = dose.taken_at + PHOTO_AFTER_PRESS
    return db.scalar(
        select(DeviceSnapshot.id)
        .where(
            DeviceSnapshot.device_id == device_id,
            DeviceSnapshot.trigger == "drawer_closed",
            DeviceSnapshot.captured_at >= dose.taken_at,
            DeviceSnapshot.captured_at < (min(end, next_press) if next_press else end),
        )
        .order_by(DeviceSnapshot.captured_at)
        .limit(1)
    )


def list_dose_photos(db: Session, user: User, dose_id: uuid.UUID, base_url: str = "") -> list[DosePhotoOut]:
    """Photos linked to one of the patient's doses, oldest first, each with a short-lived link.

    A photo belongs to the dose when the camera matched it (an event of the dose carries a reading of the
    photo), or when the bottle took it right after the press that recorded the dose (_photo_after_press).
    Relative links (local storage) are made absolute with base_url.
    """
    dose = dose_service.get_owned_dose(db, user, dose_id)
    matched = (
        select(CameraReading.snapshot_id)
        .join(ScheduleEvent, ScheduleEvent.reading_id == CameraReading.id)
        .where(ScheduleEvent.matched_dose_id == dose.id)
    )
    snapshots = db.scalars(
        select(DeviceSnapshot)
        .where(
            or_(DeviceSnapshot.id.in_(matched), DeviceSnapshot.id == _photo_after_press(db, dose)),
            DeviceSnapshot.user_id == user.id,
            DeviceSnapshot.status != "deleted",
            DeviceSnapshot.deleted_at.is_(None),
        )
        .order_by(DeviceSnapshot.captured_at)
        .options(selectinload(DeviceSnapshot.readings))
    ).all()

    photos = []
    for snapshot in snapshots:
        url, expires_at = photo_link(snapshot, base_url)
        photos.append(
            DosePhotoOut(
                snapshot_id=snapshot.id,
                captured_at=snapshot.captured_at,
                url=url,
                expires_at=expires_at,
                readings=[PhotoReadingOut.model_validate(r, from_attributes=True) for r in snapshot.readings],
            )
        )
    return photos


def read_linked_file(token: str) -> bytes:
    """The JPEG a local-storage photo link points at. Supabase links never reach this API."""
    key = read_file_token(token)
    storage = get_storage()
    if not isinstance(storage, LocalStorage):
        raise NotFound("Photo not found.", code="PHOTO_NOT_FOUND")
    try:
        return storage.get(key)
    except StorageError as exc:  # missing (deleted after retention) or unreadable
        raise NotFound("Photo not found.", code="PHOTO_NOT_FOUND") from exc
