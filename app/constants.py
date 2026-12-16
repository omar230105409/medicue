"""Allowed values that mirror the CHECK constraints in db/mydb.sql. Reuse them in schemas."""

from enum import IntEnum
from typing import Literal


class Role(IntEnum):
    ADMIN = 0
    PATIENT = 1
    CAREGIVER = 2


DOSE_STATUSES = ("pending", "taken", "missed", "skipped", "late")
DoseStatus = Literal["pending", "taken", "missed", "skipped", "late"]

DOSE_SOURCES = ("device", "app", "auto")
DoseSource = Literal["device", "app", "auto"]

# Events the bottle sends. The drawer bottle (one drawer, 4 slots, camera on top) sends drawer_* with no
# slot number; the worker writes the camera_* ones after reading a photo (migration 0006).
DEVICE_EVENT_TYPES = (
    "slot_opened",
    "slot_closed",
    "reminder_started",
    "reminder_ignored",
    "sensor_error",
    "drawer_opened",
    "drawer_closed",
)
DeviceEventType = Literal[
    "slot_opened",
    "slot_closed",
    "reminder_started",
    "reminder_ignored",
    "sensor_error",
    "drawer_opened",
    "drawer_closed",
]
CAMERA_EVENT_TYPES = ("pill_removed", "intake_not_seen", "strip_unreadable", "camera_error")
CameraEventType = Literal["pill_removed", "intake_not_seen", "strip_unreadable", "camera_error"]
EVENT_TYPES = DEVICE_EVENT_TYPES + CAMERA_EVENT_TYPES
EventType = DeviceEventType | CameraEventType

NOTIFICATION_TYPES = (
    "dose_due",
    "dose_missed",
    "low_supply",
    "device_offline",
    "caregiver_missed",
    "dose_unconfirmed",
    "wrong_slot",
    "strip_unreadable",
    "possible_double_dose",
    "caregiver_invite",
    "caregiver_accepted",
)
NotificationType = Literal[
    "dose_due",
    "dose_missed",
    "low_supply",
    "device_offline",
    "caregiver_missed",
    "dose_unconfirmed",
    "wrong_slot",
    "strip_unreadable",
    "possible_double_dose",
    "caregiver_invite",
    "caregiver_accepted",
]

CAREGIVER_LINK_STATUSES = ("pending", "accepted")  # migration 0008
CaregiverLinkStatus = Literal["pending", "accepted"]

# Camera (migration 0006). See docs/CAMERA_VISION_PLAN.md and computer_vision/README.md.
VERIFIED_BY = ("camera", "device", "app", "auto")  # device = the drawer/lid rule without the camera
VerifiedBy = Literal["camera", "device", "app", "auto"]

SNAPSHOT_TRIGGERS = ("drawer_closed", "data_collection")
SnapshotTrigger = Literal["drawer_closed", "data_collection"]

SNAPSHOT_STATUSES = ("queued", "processing", "done", "failed", "deleted")
SnapshotStatus = Literal["queued", "processing", "done", "failed", "deleted"]

STRIP_SIDES = ("front", "back", "mixed", "none")  # which side of the blister strip faces the camera
StripSide = Literal["front", "back", "mixed", "none"]

CAMERA_MODES = ("off", "shadow", "on")
CameraMode = Literal["off", "shadow", "on"]
