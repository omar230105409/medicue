import uuid

from fastapi import APIRouter, Depends, Path, Request, status
from sqlalchemy.orm import Session

from app.core.deps import get_current_user
from app.core.rate_limit import CAMERA_TEST_LIMIT, PAIR_LIMIT, limiter, user_key
from app.database import get_db
from app.models import User
from app.schemas.camera import CameraTestOut, SlotPositionsIn, SlotPositionsOut
from app.schemas.device import DeviceOut, DevicePairRequest, DeviceUpdate, SlotAssign, SlotOut, SlotRefill
from app.services import camera_test_service, device_service

router = APIRouter(prefix="/devices", tags=["devices"])

SlotNumber = Path(ge=1, le=32)


@router.post("/pair", response_model=DeviceOut)
@limiter.limit(PAIR_LIMIT)
def pair_device(
    request: Request,
    data: DevicePairRequest,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    """Pair a bottle using the serial number and the 6-digit code shown on its screen.
    Limited to 10 tries per minute; a code stops working after 5 wrong tries."""
    return device_service.to_out(device_service.pair_device(db, user, data))


@router.get("", response_model=list[DeviceOut])
def list_devices(user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    return [device_service.to_out(d) for d in device_service.list_devices(db, user)]


@router.get("/{device_id}", response_model=DeviceOut)
def get_device(device_id: uuid.UUID, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    return device_service.to_out(device_service.get_device(db, user, device_id))


@router.patch("/{device_id}", response_model=DeviceOut)
def update_device(
    device_id: uuid.UUID,
    data: DeviceUpdate,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    """Rename the bottle and/or switch its camera on or off. Send only the fields that change."""
    return device_service.to_out(device_service.update_device(db, user, device_id, data))


@router.delete("/{device_id}", status_code=status.HTTP_204_NO_CONTENT)
def unpair_device(
    device_id: uuid.UUID, user: User = Depends(get_current_user), db: Session = Depends(get_db)
):
    """Unpair the bottle. Its slots are emptied and their schedules stopped."""
    device_service.unpair_device(db, user, device_id)


@router.get(
    "/{device_id}/camera-test",
    response_model=CameraTestOut,
    responses={
        429: {"description": "Too many camera tests."},
        503: {"description": "VISION_NOT_READY or STORAGE_UNAVAILABLE."},
    },
)
# Reading a photo with the model costs CPU and holds a database connection, so this is limited
# per account, not per address: one phone on a loop must not take the API down for everyone.
@limiter.limit(CAMERA_TEST_LIMIT, key_func=user_key)
def camera_test(
    device_id: uuid.UUID,
    request: Request,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    """The bottle's newest photo with an outline around each slot and each pill found in it. For trying
    out the camera: it never changes a dose."""
    return camera_test_service.camera_test(db, user, device_id, base_url=str(request.base_url))


@router.get("/{device_id}/camera/slot-positions", response_model=SlotPositionsOut)
def get_slot_positions(
    device_id: uuid.UUID, user: User = Depends(get_current_user), db: Session = Depends(get_db)
):
    """Where the slots are in this bottle's photos, as marked by its owner."""
    return camera_test_service.get_slot_positions(db, user, device_id)


@router.put(
    "/{device_id}/camera/slot-positions",
    response_model=SlotPositionsOut,
    responses={
        400: {"description": "SLOT_POSITIONS_INVALID: crossed, mirrored or too small, or not 1 per wall."},
        404: {"description": "DEVICE_NOT_FOUND or PHOTO_NOT_FOUND."},
        429: {"description": "Too many tries."},
        503: {"description": "VISION_NOT_READY or STORAGE_UNAVAILABLE."},
    },
)
@limiter.limit(CAMERA_TEST_LIMIT, key_func=user_key)
def set_slot_positions(
    device_id: uuid.UUID,
    data: SlotPositionsIn,
    request: Request,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    """Say where the slots are in the bottle's photos, marked on one of its test photos. Needed once per
    bottle when the drawer has no corner markers, and again if the camera moves."""
    return camera_test_service.set_slot_positions(db, user, device_id, data)


@router.delete("/{device_id}/camera/slot-positions", status_code=status.HTTP_204_NO_CONTENT)
def clear_slot_positions(
    device_id: uuid.UUID, user: User = Depends(get_current_user), db: Session = Depends(get_db)
):
    """Forget the slot positions."""
    camera_test_service.clear_slot_positions(db, user, device_id)


@router.get("/{device_id}/slots", response_model=list[SlotOut])
def list_slots(device_id: uuid.UUID, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    return [device_service.slot_to_out(s) for s in device_service.list_slots(db, user, device_id)]


@router.put("/{device_id}/slots/{slot_number}", response_model=SlotOut)
def assign_slot(
    device_id: uuid.UUID,
    data: SlotAssign,
    slot_number: int = SlotNumber,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    """Put a medicine in a slot, or empty it with medicine_id = null."""
    return device_service.slot_to_out(device_service.assign_slot(db, user, device_id, slot_number, data))


@router.patch("/{device_id}/slots/{slot_number}/refill", response_model=SlotOut)
def refill_slot(
    device_id: uuid.UUID,
    data: SlotRefill,
    slot_number: int = SlotNumber,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    """Set how many pills are in the slot after a refill."""
    slot = device_service.refill_slot(db, user, device_id, slot_number, data.pills_remaining)
    return device_service.slot_to_out(slot)
