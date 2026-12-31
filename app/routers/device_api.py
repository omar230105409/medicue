"""Endpoints the smart bottle calls. Authenticated with X-Device-Serial + X-Device-Secret."""

from fastapi import APIRouter, Depends, File, Form, Request, UploadFile, status
from pydantic import AwareDatetime
from sqlalchemy.orm import Session

from app.constants import SnapshotTrigger
from app.core.deps import get_current_device
from app.core.rate_limit import SNAPSHOT_LIMIT, device_key, limiter
from app.database import get_db
from app.models import Device
from app.schemas.camera import CAPTURE_ID_PATTERN, SnapshotAccepted, SnapshotDuplicate
from app.schemas.device_api import (
    DeviceEventsBatch,
    DeviceEventsResult,
    DeviceScheduleOut,
    HeartbeatIn,
    PairingCodeIn,
)
from app.services import device_service, event_service, snapshot_service

router = APIRouter(prefix="/device-api", tags=["device api (bottle)"])


@router.get("/schedule", response_model=DeviceScheduleOut)
def get_schedule(device: Device = Depends(get_current_device), db: Session = Depends(get_db)):
    """Pending doses for the next 24 hours plus the owner's bottle settings. Poll every few minutes
    and keep a local copy so reminders still work when Wi-Fi is down."""
    result = event_service.get_device_schedule(db, device)
    result.camera_active = snapshot_service.camera_active(device)
    db.commit()  # last_seen_at
    return result


@router.post("/events", response_model=DeviceEventsResult)
def post_events(
    data: DeviceEventsBatch, device: Device = Depends(get_current_device), db: Session = Depends(get_db)
):
    """Send one or more events, in any order (batch them after being offline). Resending is safe:
    duplicates are counted, not stored twice. A slot_opened event confirms the matching dose."""
    result = event_service.ingest_events(db, device, data.events)
    db.commit()
    return result


@router.post("/heartbeat", status_code=status.HTTP_204_NO_CONTENT)
def heartbeat(data: HeartbeatIn, device: Device = Depends(get_current_device), db: Session = Depends(get_db)):
    """Call every 5 minutes. Marks the bottle online and records its firmware version."""
    device.firmware_version = data.firmware_version
    db.commit()


@router.post("/pairing-code", status_code=status.HTTP_204_NO_CONTENT)
def set_pairing_code(
    data: PairingCodeIn, device: Device = Depends(get_current_device), db: Session = Depends(get_db)
):
    """While unpaired without a valid code, the bottle generates a random 6-digit code, prints it on its
    serial port (it has no screen) and registers it here. The code stops working after pairing or after
    5 wrong tries."""
    device_service.set_pairing_code(db, device, data.pairing_code)
    db.commit()


def _device_for_rate_limit(request: Request, device: Device = Depends(get_current_device)) -> Device:
    """The authenticated bottle, remembered on the request so rate limits count per bottle, not per IP."""
    request.state.rate_limit_device_id = str(device.id)
    return device


@router.post(
    "/snapshots",
    status_code=status.HTTP_202_ACCEPTED,
    response_model=SnapshotAccepted,
    responses={
        409: {
            "model": SnapshotDuplicate,
            "description": "DUPLICATE_SNAPSHOT (body has snapshot_id: stop retrying), CAMERA_OFF, "
            "CAMERA_DISABLED, DEVICE_NOT_PAIRED or PHOTO_CONSENT_MISSING.",
        },
        400: {"description": "CAPTURED_AT_IN_FUTURE: more than 5 minutes ahead; sync the clock."},
        413: {
            "description": "SNAPSHOT_TOO_LARGE: larger than SNAPSHOT_MAX_BYTES (250 KB). "
            "REQUEST_TOO_LARGE: the whole request is over MAX_REQUEST_BYTES (1 MB)."
        },
        415: {"description": "NOT_A_JPEG."},
        429: {"description": "RATE_LIMITED: more than 10 uploads a minute from this bottle."},
        503: {"description": "STORAGE_UNAVAILABLE: try again later."},
    },
)
@limiter.limit(SNAPSHOT_LIMIT, key_func=device_key)
def upload_snapshot(
    request: Request,
    capture_id: str = Form(
        pattern=CAPTURE_ID_PATTERN,
        description="Unique per photo on this bottle (8-64 of A-Z a-z 0-9 _ -). Resending it is safe.",
    ),
    captured_at: AwareDatetime = Form(description="When the photo was taken, with timezone (UTC 'Z')."),
    trigger: SnapshotTrigger = Form(description="drawer_closed normally; data_collection for training."),
    image: UploadFile = File(description="1024x768 JPEG, at most 250 KB."),
    device: Device = Depends(_device_for_rate_limit),
    db: Session = Depends(get_db),
):
    """Upload one photo of the drawer, taken after it closed (only while /schedule says camera_active).
    The photo is stored privately and queued for the vision worker; 202 means it was accepted."""
    snapshot = snapshot_service.save_snapshot(
        db, device, capture_id=capture_id, captured_at=captured_at, trigger=trigger, image=image.file
    )
    db.commit()
    return SnapshotAccepted(snapshot_id=snapshot.id, status="queued")
