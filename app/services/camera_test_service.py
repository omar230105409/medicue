"""The app's "Camera test" page: the bottle's newest photo and where the camera found each slot and pill, and
the slot positions the owner marks on it.

Nothing here writes a reading or decides a dose (camera_service does that, in the worker). The photo is read
on request, so numpy/OpenCV must be installed where the API runs (requirements-vision.txt).
"""

import logging
import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from functools import lru_cache

from sqlalchemy import select
from sqlalchemy.orm import Session

from app import storage
from app.config import settings
from app.core import timeutil
from app.exceptions import AppError, BadRequest, Conflict, NotFound
from app.models import Device, DeviceSnapshot, User
from app.schemas.camera import (
    CameraTestOut,
    CameraTestPhoto,
    CameraTestPill,
    CameraTestSlot,
    SlotPositionsIn,
    SlotPositionsOut,
)
from app.services import camera_service, device_service, snapshot_service

logger = logging.getLogger(__name__)


class VisionNotReady(AppError):
    status_code = 503
    code = "VISION_NOT_READY"


def _problem(device: Device) -> str | None:
    try:
        snapshot_service.require_camera(device)
    except Conflict as exc:
        return exc.detail
    return None


@lru_cache(maxsize=32)
def _inspect(storage_key: str, sha256: str, hardware_version: str, counter: object, positions: object | None):
    """One photo's boxes. A stored photo never changes, so the page can ask every few seconds cheaply."""
    from computer_vision import runtime

    return runtime.inspect_photo(storage.get_storage().get(storage_key), hardware_version, counter, positions)


def _photos(user: User, device: Device):
    """The photos of this bottle that this user may see: never a previous owner's."""
    return select(DeviceSnapshot).where(
        DeviceSnapshot.device_id == device.id,
        DeviceSnapshot.user_id == user.id,
        DeviceSnapshot.status != "deleted",
        DeviceSnapshot.deleted_at.is_(None),
    )


@contextmanager
def _vision_errors(device: Device) -> Iterator[None]:
    """Turn what can go wrong while reading a photo into answers for the app."""
    try:
        yield
    except storage.ObjectNotFound:
        raise
    except storage.StorageError as exc:
        raise snapshot_service.StorageUnavailable("Photo storage is unavailable. Try again later.") from exc
    except ImportError as exc:
        # What the operator must do is in the log; the patient only needs to know it is not them.
        logger.error("camera test needs the vision packages: pip install -r requirements-vision.txt")
        raise VisionNotReady("The camera test isn't available right now. Try again later.") from exc
    except (FileNotFoundError, ValueError) as exc:  # model file missing, unknown drawer layout
        # The reason names the model's path on the server, so it stays in the log.
        logger.exception("camera test of device %s failed", device.id)
        raise VisionNotReady("The camera test isn't available right now. Try again later.") from exc


def camera_test(db: Session, user: User, device_id: uuid.UUID, base_url: str = "") -> CameraTestOut:
    device = device_service.get_device(db, user, device_id)
    snapshot = db.scalar(_photos(user, device).order_by(DeviceSnapshot.captured_at.desc()).limit(1))
    problem = _problem(device)
    if snapshot is None:
        return CameraTestOut(problem=problem, photo=None)

    try:
        with _vision_errors(device):
            counter = camera_service.get_counter(settings.vision_counter, settings.vision_model_path)
            positions = camera_service.slot_positions(device)
            seen = _inspect(
                snapshot.storage_key, snapshot.sha256, device.hardware_version, counter, positions
            )
    except storage.ObjectNotFound:
        return CameraTestOut(problem=problem, photo=None)

    url, expires_at = snapshot_service.photo_link(snapshot, base_url)
    medicines = {slot.slot_number: slot.medicine.name for slot in device.slots if slot.medicine}
    return CameraTestOut(
        problem=problem,
        photo=CameraTestPhoto(
            snapshot_id=snapshot.id,
            captured_at=snapshot.captured_at,
            url=url,
            expires_at=expires_at,
            width=seen.width,
            height=seen.height,
            aligned=seen.aligned,
            markers_found=len(seen.markers_found),
            markers_total=seen.markers_total,
            slot_edges=device.slot_positions["edges"] if device.slot_positions else None,
            error=seen.error,
            model_version=seen.model_version,
            slots=[_slot_out(slot, medicines) for slot in seen.slots],
        ),
    )


# ---------------------------------------------------------------- slot positions


def get_slot_positions(db: Session, user: User, device_id: uuid.UUID) -> SlotPositionsOut:
    return _positions_out(device_service.get_device(db, user, device_id))


def set_slot_positions(
    db: Session, user: User, device_id: uuid.UUID, data: SlotPositionsIn
) -> SlotPositionsOut:
    """Keep the positions the owner marked on one of the bottle's photos, after checking on that photo that
    they can be used. Its guard markers are kept too: they show later whether the camera moved."""
    device = device_service.get_device(db, user, device_id)
    snapshot = db.scalar(_photos(user, device).where(DeviceSnapshot.id == data.snapshot_id))
    if snapshot is None:
        raise NotFound("That photo is no longer available. Take a new one.", code="PHOTO_NOT_FOUND")

    try:
        with _vision_errors(device):
            from computer_vision.runtime.inspection import check_positions

            jpeg = storage.get_storage().get(snapshot.storage_key)
            positions, error = check_positions(jpeg, device.hardware_version, data.edges)
    except storage.ObjectNotFound as exc:
        raise NotFound("That photo is no longer available. Take a new one.", code="PHOTO_NOT_FOUND") from exc
    if positions is None:
        logger.info("slot positions of device %s refused: %s", device.id, error)
        raise BadRequest(
            "These positions don't fit the drawer. Put each line on the wall between two slots, with slot 1 "
            "first.",
            code="SLOT_POSITIONS_INVALID",
        )
    # From set_at on, slot numbers can mean other slots than before: see camera_service._previous_count.
    device.slot_positions = {**positions.to_json(), "set_at": timeutil.utcnow().isoformat()}
    db.commit()
    db.refresh(device)
    return _positions_out(device)


def clear_slot_positions(db: Session, user: User, device_id: uuid.UUID) -> None:
    device = device_service.get_device(db, user, device_id)
    device.slot_positions = None
    db.commit()


def _positions_out(device: Device) -> SlotPositionsOut:
    stored = device.slot_positions or {}
    return SlotPositionsOut(edges=stored.get("edges"), guard_markers=len(stored.get("guards", {})))


def _slot_out(slot, medicines: dict[int, str]) -> CameraTestSlot:
    reading = slot.reading
    return CameraTestSlot(
        slot_number=reading.slot_number,
        pills_left=reading.pills_left,
        pockets_used=reading.pockets_used,
        strip_side=reading.strip_side,
        confidence=reading.confidence,
        medicine_name=medicines.get(reading.slot_number),
        sure=reading.pills_left is not None and reading.confidence >= settings.camera_confidence_min,
        outline=slot.outline,
        pills=[
            CameraTestPill(full=p.cls.startswith("full_"), score=round(p.score, 3), outline=p.outline)
            for p in slot.pockets
        ],
    )
