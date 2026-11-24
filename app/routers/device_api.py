"""Endpoints the smart bottle calls. Authenticated with X-Device-Serial + X-Device-Secret."""

from fastapi import APIRouter, Depends, status
from sqlalchemy.orm import Session

from app.core.deps import get_current_device
from app.database import get_db
from app.models import Device
from app.schemas.device_api import (
    DeviceEventsBatch,
    DeviceEventsResult,
    DeviceScheduleOut,
    HeartbeatIn,
    PairingCodeIn,
)
from app.services import device_service, event_service

router = APIRouter(prefix="/device-api", tags=["device api (bottle)"])


@router.get("/schedule", response_model=DeviceScheduleOut)
def get_schedule(device: Device = Depends(get_current_device), db: Session = Depends(get_db)):
    """Pending doses for the next 24 hours plus the owner's bottle settings. Poll every few minutes
    and keep a local copy so reminders still work when Wi-Fi is down."""
    result = event_service.get_device_schedule(db, device)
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
    """While unpaired, the bottle generates a random 6-digit code, shows it on the OLED and
    registers it here. The code stops working after pairing or after 5 wrong tries."""
    device_service.set_pairing_code(db, device, data.pairing_code)
    db.commit()
