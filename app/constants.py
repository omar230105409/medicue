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

EVENT_TYPES = ("slot_opened", "slot_closed", "reminder_started", "reminder_ignored", "sensor_error")
EventType = Literal["slot_opened", "slot_closed", "reminder_started", "reminder_ignored", "sensor_error"]

NOTIFICATION_TYPES = ("dose_due", "dose_missed", "low_supply", "device_offline", "caregiver_missed")
NotificationType = Literal["dose_due", "dose_missed", "low_supply", "device_offline", "caregiver_missed"]
