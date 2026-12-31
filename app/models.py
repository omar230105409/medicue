"""SQLAlchemy models that mirror db/mydb.sql plus the Alembic migrations on top of it.

The database is created by Alembic (0001 = the dump), never by Base.metadata.create_all().
Defaults are server_default so the model and the database agree.
"""

import uuid
from datetime import date, datetime, time
from typing import Any

from sqlalchemy import (
    BigInteger,
    Boolean,
    CheckConstraint,
    Date,
    DateTime,
    Float,
    ForeignKey,
    Identity,
    Index,
    Integer,
    SmallInteger,
    String,
    Text,
    Time,
    UniqueConstraint,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.database import Base

UUID_PK = {"primary_key": True, "server_default": text("gen_random_uuid()")}


class User(Base):
    __tablename__ = "users"
    __table_args__ = (CheckConstraint("role = ANY (ARRAY[0, 1, 2])", name="users_role_check"),)

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), **UUID_PK)
    email: Mapped[str] = mapped_column(Text, unique=True)
    password_hash: Mapped[str] = mapped_column(Text)
    full_name: Mapped[str] = mapped_column(Text)
    timezone: Mapped[str] = mapped_column(Text, server_default=text("'UTC'"))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=text("now()"))
    role: Mapped[int] = mapped_column(SmallInteger, server_default=text("1"))
    phone_number: Mapped[str | None] = mapped_column(String(20))
    consent_accepted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))  # migration 0002
    photo_consent_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))  # migration 0006
    # Google account id (the ID token's `sub`) once the user signs in with Google; migration 0009
    google_sub: Mapped[str | None] = mapped_column(Text, unique=True)

    settings: Mapped["UserSettings"] = relationship(
        back_populates="user", uselist=False, cascade="all, delete-orphan"
    )
    refresh_tokens: Mapped[list["RefreshToken"]] = relationship(
        back_populates="user", cascade="all, delete-orphan"
    )
    medicines: Mapped[list["Medicine"]] = relationship(back_populates="user", cascade="all, delete-orphan")
    devices: Mapped[list["Device"]] = relationship(back_populates="owner")
    notifications: Mapped[list["Notification"]] = relationship(
        back_populates="user", foreign_keys="Notification.user_id", cascade="all, delete-orphan"
    )


class UserSettings(Base):
    __tablename__ = "user_settings"

    user_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("users.id", ondelete="CASCADE"), primary_key=True
    )
    snooze_min: Mapped[int] = mapped_column(Integer, server_default=text("10"))
    missed_after_min: Mapped[int] = mapped_column(Integer, server_default=text("60"))
    low_supply_pills: Mapped[int] = mapped_column(Integer, server_default=text("5"))
    buzzer: Mapped[bool] = mapped_column(Boolean, server_default=text("true"))
    led_color: Mapped[str] = mapped_column(Text, server_default=text("'blue'"))
    quiet_hours_start: Mapped[time | None] = mapped_column(Time)
    quiet_hours_end: Mapped[time | None] = mapped_column(Time)

    user: Mapped[User] = relationship(back_populates="settings")


class RefreshToken(Base):
    __tablename__ = "refresh_tokens"
    __table_args__ = (Index("idx_refresh_user", "user_id"),)

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), **UUID_PK)
    user_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), ForeignKey("users.id", ondelete="CASCADE"))
    token_hash: Mapped[str] = mapped_column(Text, unique=True)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    user: Mapped[User] = relationship(back_populates="refresh_tokens")


class PasswordResetCode(Base):  # migration 0005
    __tablename__ = "password_reset_codes"
    __table_args__ = (Index("idx_password_reset_codes_user", "user_id", text("created_at DESC")),)

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), **UUID_PK)
    user_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), ForeignKey("users.id", ondelete="CASCADE"))
    code_hash: Mapped[str] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=text("now()"))
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    used_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    failed_attempts: Mapped[int] = mapped_column(Integer, server_default=text("0"))


class Device(Base):
    __tablename__ = "devices"
    __table_args__ = (Index("idx_devices_owner", "owner_id"),)

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), **UUID_PK)
    serial_number: Mapped[str] = mapped_column(Text, unique=True)
    owner_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("users.id", ondelete="SET NULL")
    )
    name: Mapped[str] = mapped_column(Text, server_default=text("'My bottle'"))
    firmware_version: Mapped[str] = mapped_column(Text, server_default=text("'1.0'"))
    last_seen_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    device_secret_hash: Mapped[str] = mapped_column(Text)
    pairing_code_hash: Mapped[str | None] = mapped_column(Text)
    pairing_failed_attempts: Mapped[int] = mapped_column(Integer, server_default=text("0"))  # migration 0003
    hardware_version: Mapped[str] = mapped_column(Text, server_default=text("'drawer-v1'"))  # migration 0006
    camera_enabled: Mapped[bool] = mapped_column(Boolean, server_default=text("true"))  # migration 0006
    # Where the slots are in this bottle's photos (computer_vision SlotPositions as JSON), migration 0013.
    slot_positions: Mapped[dict | None] = mapped_column(JSONB(none_as_null=True))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=text("now()"))

    owner: Mapped[User | None] = relationship(back_populates="devices")
    slots: Mapped[list["Slot"]] = relationship(back_populates="device", cascade="all, delete-orphan")
    events: Mapped[list["ScheduleEvent"]] = relationship(
        back_populates="device", cascade="all, delete-orphan"
    )


class Slot(Base):
    __tablename__ = "slots"
    __table_args__ = (
        UniqueConstraint("device_id", "slot_number", name="slots_device_id_slot_number_key"),
        CheckConstraint("pills_remaining >= 0", name="slots_pills_remaining_check"),
        CheckConstraint("slot_number >= 1", name="slots_slot_number_check"),
        Index("idx_slots_medicine", "medicine_id"),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), **UUID_PK)
    device_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("devices.id", ondelete="CASCADE")
    )
    slot_number: Mapped[int] = mapped_column(Integer)
    medicine_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("medicines.id", ondelete="SET NULL")
    )
    pills_remaining: Mapped[int] = mapped_column(Integer, server_default=text("0"))

    device: Mapped[Device] = relationship(back_populates="slots")
    medicine: Mapped["Medicine | None"] = relationship(back_populates="slots")
    schedules: Mapped[list["Schedule"]] = relationship(back_populates="slot")


class MedicineCatalog(Base):
    __tablename__ = "medicine_catalog"
    __table_args__ = (
        Index(
            "idx_catalog_generic_trgm",
            "generic_name",
            postgresql_using="gin",
            postgresql_ops={"generic_name": "gin_trgm_ops"},
        ),
        Index(
            "idx_catalog_name_trgm",
            "name",
            postgresql_using="gin",
            postgresql_ops={"name": "gin_trgm_ops"},
        ),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    name: Mapped[str] = mapped_column(Text)
    generic_name: Mapped[str | None] = mapped_column(Text)
    strength: Mapped[str | None] = mapped_column(Text)
    form: Mapped[str | None] = mapped_column(Text)
    uses: Mapped[str | None] = mapped_column(Text)
    warnings: Mapped[str | None] = mapped_column(Text)


class Medicine(Base):
    __tablename__ = "medicines"
    __table_args__ = (
        CheckConstraint("pills_amount_taken > 0", name="medicines_pills_amount_taken_check"),
        Index("idx_medicines_user", "user_id"),
        Index("idx_medicines_user_updated", "user_id", "updated_at"),  # 0010
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), **UUID_PK)
    user_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), ForeignKey("users.id", ondelete="CASCADE"))
    catalog_id: Mapped[int | None] = mapped_column(
        Integer, ForeignKey("medicine_catalog.id", ondelete="SET NULL")
    )
    name: Mapped[str] = mapped_column(Text)
    pills_amount_taken: Mapped[int] = mapped_column(Integer, server_default=text("1"))
    notes: Mapped[str | None] = mapped_column(Text)
    is_active: Mapped[bool] = mapped_column(Boolean, server_default=text("true"))  # migration 0002
    archived_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))  # migration 0002
    updated_at: Mapped[datetime] = mapped_column(  # migration 0010, set by a trigger
        DateTime(timezone=True), server_default=text("now()")
    )

    user: Mapped[User] = relationship(back_populates="medicines")
    catalog_item: Mapped[MedicineCatalog | None] = relationship()
    slots: Mapped[list[Slot]] = relationship(back_populates="medicine")
    schedules: Mapped[list["Schedule"]] = relationship(
        back_populates="medicine", cascade="all, delete-orphan"
    )


class Schedule(Base):
    __tablename__ = "schedules"
    __table_args__ = (
        CheckConstraint("(end_date IS NULL) OR (end_date >= start_date)", name="schedules_check"),
        CheckConstraint("jsonb_typeof(days_of_week) = 'array'::text", name="schedules_days_of_week_check"),
        CheckConstraint("every_n_days >= 1", name="schedules_every_n_days_check"),
        CheckConstraint("jsonb_typeof(times) = 'array'::text", name="schedules_times_check"),
        Index("idx_schedules_active", "is_active", postgresql_where=text("is_active")),
        Index("idx_schedules_slot", "slot_id"),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), **UUID_PK)
    medicine_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("medicines.id", ondelete="CASCADE")
    )
    slot_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), ForeignKey("slots.id", ondelete="CASCADE"))
    times: Mapped[list[Any]] = mapped_column(JSONB)
    days_of_week: Mapped[list[Any]] = mapped_column(
        JSONB, server_default=text("'[1, 2, 3, 4, 5, 6, 7]'::jsonb")
    )
    start_date: Mapped[date] = mapped_column(Date)
    end_date: Mapped[date | None] = mapped_column(Date)
    every_n_days: Mapped[int] = mapped_column(Integer, server_default=text("1"))
    is_active: Mapped[bool] = mapped_column(Boolean, server_default=text("true"))
    updated_at: Mapped[datetime] = mapped_column(  # migration 0010, set by a trigger
        DateTime(timezone=True), server_default=text("now()")
    )

    medicine: Mapped[Medicine] = relationship(back_populates="schedules")
    slot: Mapped[Slot] = relationship(back_populates="schedules")
    dose_logs: Mapped[list["DoseLog"]] = relationship(back_populates="schedule", cascade="all, delete-orphan")


class DoseLog(Base):
    __tablename__ = "dose_logs"
    __table_args__ = (
        UniqueConstraint("schedule_id", "scheduled_at", name="dose_logs_schedule_id_scheduled_at_key"),
        CheckConstraint(
            "source = ANY (ARRAY['device'::text, 'app'::text, 'auto'::text])", name="dose_logs_source_check"
        ),
        CheckConstraint(
            "status = ANY (ARRAY['pending'::text, 'taken'::text, 'missed'::text, "
            "'skipped'::text, 'late'::text])",
            name="dose_logs_status_check",
        ),
        CheckConstraint(  # migration 0006
            "verified_by IS NULL OR verified_by = ANY (ARRAY['camera'::text, 'device'::text, 'app'::text, "
            "'auto'::text])",
            name="dose_logs_verified_by_check",
        ),
        Index("idx_dose_logs_due", "scheduled_at", postgresql_where=text("status = 'pending'::text")),
        Index("idx_dose_logs_history", "schedule_id", text("scheduled_at DESC")),
        Index("idx_dose_logs_updated", "updated_at"),  # 0010
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), **UUID_PK)
    schedule_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("schedules.id", ondelete="CASCADE")
    )
    scheduled_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    taken_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    status: Mapped[str] = mapped_column(Text, server_default=text("'pending'"))
    source: Mapped[str | None] = mapped_column(Text)
    verified_by: Mapped[str | None] = mapped_column(Text)  # migration 0006
    confidence: Mapped[float | None] = mapped_column(Float)  # migration 0006
    updated_at: Mapped[datetime] = mapped_column(  # migration 0010, set by a trigger
        DateTime(timezone=True), server_default=text("now()")
    )
    snooze_count: Mapped[int] = mapped_column(Integer, server_default=text("0"))  # migration 0010
    snoozed_until: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))  # migration 0010
    client_event_id: Mapped[uuid.UUID | None] = mapped_column(  # migration 0010
        UUID(as_uuid=True), unique=True
    )
    needs_confirmation: Mapped[bool] = mapped_column(Boolean, server_default=text("false"))  # migration 0006

    schedule: Mapped[Schedule] = relationship(back_populates="dose_logs")


class ScheduleEvent(Base):
    __tablename__ = "schedule_events"
    # The table was renamed from device_events; its constraint/index names kept the old prefix.
    __table_args__ = (
        UniqueConstraint(
            "device_id",
            "slot_number",
            "type",
            "occurred_at",
            name="device_events_device_id_slot_number_type_occurred_at_key",
            postgresql_nulls_not_distinct=True,  # migration 0002
        ),
        CheckConstraint(
            "type = ANY (ARRAY['slot_opened'::text, 'slot_closed'::text, 'reminder_started'::text, "
            "'reminder_ignored'::text, 'sensor_error'::text, 'drawer_opened'::text, 'drawer_closed'::text, "
            "'pill_removed'::text, 'intake_not_seen'::text, 'strip_unreadable'::text, 'camera_error'::text])",
            name="device_events_type_check",  # extended in migration 0006
        ),
        Index("idx_device_events_schedule", "schedule_id"),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), **UUID_PK)
    device_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("devices.id", ondelete="CASCADE")
    )
    slot_number: Mapped[int | None] = mapped_column(Integer)
    type: Mapped[str] = mapped_column(Text)
    occurred_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    matched_dose_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("dose_logs.id", ondelete="SET NULL")
    )
    schedule_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("schedules.id", ondelete="SET NULL")
    )
    confidence: Mapped[float | None] = mapped_column(Float)  # migration 0006, camera events only
    pills_seen: Mapped[int | None] = mapped_column(Integer)  # migration 0006, camera events only
    reading_id: Mapped[uuid.UUID | None] = mapped_column(  # migration 0006
        UUID(as_uuid=True), ForeignKey("camera_readings.id", ondelete="SET NULL")
    )

    device: Mapped[Device] = relationship(back_populates="events")
    matched_dose: Mapped[DoseLog | None] = relationship()
    schedule: Mapped[Schedule | None] = relationship()


class Caregiver(Base):
    __tablename__ = "caregivers"
    __table_args__ = (
        UniqueConstraint("patient_id", "caregiver_id", name="caregivers_patient_id_caregiver_id_key"),
        CheckConstraint("patient_id <> caregiver_id", name="caregivers_check"),
        CheckConstraint(
            "status = ANY (ARRAY['pending'::text, 'accepted'::text])", name="caregivers_status_check"
        ),  # migration 0012
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), **UUID_PK)
    patient_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("users.id", ondelete="CASCADE")
    )
    caregiver_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("users.id", ondelete="CASCADE")
    )
    notify_on_missed: Mapped[bool] = mapped_column(Boolean, server_default=text("true"))
    # Migration 0012: a new link is 'pending' until the caregiver accepts it. Rows from before 0012
    # are 'accepted'. Only accepted links give access to the patient's data or send alerts.
    status: Mapped[str] = mapped_column(Text, server_default=text("'accepted'::text"))
    created_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), server_default=text("now()"))
    accepted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    patient: Mapped[User] = relationship(foreign_keys=[patient_id])
    caregiver: Mapped[User] = relationship(foreign_keys=[caregiver_id])


class Notification(Base):
    __tablename__ = "notifications"
    __table_args__ = (
        CheckConstraint(
            "type = ANY (ARRAY['dose_due'::text, 'dose_missed'::text, 'low_supply'::text, "
            "'device_offline'::text, 'caregiver_missed'::text, 'dose_unconfirmed'::text, 'wrong_slot'::text, "
            "'strip_unreadable'::text, 'possible_double_dose'::text, 'caregiver_invite'::text, "
            "'caregiver_accepted'::text])",
            name="notifications_type_check",  # extended in migrations 0006 and 0012
        ),
        Index("idx_notifications_user", "user_id", text("created_at DESC")),
        Index("idx_notifications_unpushed", "created_at", postgresql_where=text("pushed_at IS NULL")),  # 0008
    )

    id: Mapped[str] = mapped_column(Text, primary_key=True)  # fixed key, e.g. dose_missed:<dose_id>
    user_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), ForeignKey("users.id", ondelete="CASCADE"))
    type: Mapped[str] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=text("now()"))
    read_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    medicine_name: Mapped[str | None] = mapped_column(Text)
    slot_number: Mapped[int | None] = mapped_column(Integer)
    scheduled_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    patient_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("users.id", ondelete="CASCADE")
    )
    details: Mapped[dict[str, Any] | None] = mapped_column(
        JSONB
    )  # migration 0007, e.g. wrong_slot's due dose
    # migration 0008: when the push job handled it (sent, no phone registered, or too old). NULL = waiting.
    pushed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    user: Mapped[User] = relationship(back_populates="notifications", foreign_keys=[user_id])
    patient: Mapped[User | None] = relationship(foreign_keys=[patient_id])


class PushToken(Base):  # migration 0008
    """A phone's Firebase Cloud Messaging registration token. One user can have several phones; a token
    belongs to one user at a time (logging in as someone else on the same phone moves it)."""

    __tablename__ = "push_tokens"
    __table_args__ = (
        UniqueConstraint("token", name="push_tokens_token_key"),
        CheckConstraint(
            "platform = ANY (ARRAY['android'::text, 'ios'::text, 'web'::text])",
            name="push_tokens_platform_check",
        ),
        Index("idx_push_tokens_user", "user_id"),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), **UUID_PK)
    user_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), ForeignKey("users.id", ondelete="CASCADE"))
    token: Mapped[str] = mapped_column(Text)
    platform: Mapped[str] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=text("now()"))
    last_seen_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=text("now()"))


class DeviceSnapshot(Base):  # migration 0006
    """One photo of the drawer, uploaded by the bottle after it closed. The JPEG is in storage."""

    __tablename__ = "device_snapshots"
    __table_args__ = (
        UniqueConstraint("device_id", "capture_id", name="device_snapshots_device_id_capture_id_key"),
        CheckConstraint(
            "trigger = ANY (ARRAY['drawer_closed'::text, 'data_collection'::text])",
            name="device_snapshots_trigger_check",
        ),
        CheckConstraint(
            "status = ANY (ARRAY['queued'::text, 'processing'::text, 'done'::text, 'failed'::text, "
            "'deleted'::text])",
            name="device_snapshots_status_check",
        ),
        CheckConstraint("size_bytes > 0", name="device_snapshots_size_bytes_check"),
        Index("idx_device_snapshots_queued", "received_at", postgresql_where=text("status = 'queued'::text")),
        Index("idx_device_snapshots_device", "device_id", text("captured_at DESC")),
        Index("idx_device_snapshots_user", "user_id"),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), **UUID_PK)
    device_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("devices.id", ondelete="CASCADE")
    )
    user_id: Mapped[uuid.UUID | None] = mapped_column(  # the bottle's owner when the photo arrived
        UUID(as_uuid=True), ForeignKey("users.id", ondelete="CASCADE")
    )
    capture_id: Mapped[str] = mapped_column(Text)
    captured_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    received_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=text("now()"))
    trigger: Mapped[str] = mapped_column(Text)
    storage_key: Mapped[str] = mapped_column(Text)
    size_bytes: Mapped[int] = mapped_column(Integer)
    sha256: Mapped[str] = mapped_column(Text)
    status: Mapped[str] = mapped_column(Text, server_default=text("'queued'"))
    attempts: Mapped[int] = mapped_column(Integer, server_default=text("0"))
    claimed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))  # migration 0007
    last_error: Mapped[str | None] = mapped_column(Text)
    processed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    deleted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    device: Mapped[Device] = relationship()
    readings: Mapped[list["CameraReading"]] = relationship(
        back_populates="snapshot", cascade="all, delete-orphan", order_by="CameraReading.slot_number"
    )


class CameraReading(Base):  # migration 0006
    """What the camera saw in one slot of one photo. pills_left is None when the slot couldn't be read."""

    __tablename__ = "camera_readings"
    __table_args__ = (
        UniqueConstraint("snapshot_id", "slot_number", name="camera_readings_snapshot_id_slot_number_key"),
        CheckConstraint("slot_number >= 1", name="camera_readings_slot_number_check"),
        CheckConstraint("pills_left IS NULL OR pills_left >= 0", name="camera_readings_pills_left_check"),
        CheckConstraint(
            "pockets_used IS NULL OR pockets_used >= 0", name="camera_readings_pockets_used_check"
        ),
        CheckConstraint(
            "strip_side = ANY (ARRAY['front'::text, 'back'::text, 'mixed'::text, 'none'::text])",
            name="camera_readings_strip_side_check",
        ),
        CheckConstraint("confidence >= 0 AND confidence <= 1", name="camera_readings_confidence_check"),
        Index("idx_camera_readings_slot", "device_id", "slot_number", text("created_at DESC")),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), **UUID_PK)
    snapshot_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("device_snapshots.id", ondelete="CASCADE")
    )
    device_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("devices.id", ondelete="CASCADE")
    )
    slot_number: Mapped[int] = mapped_column(Integer)
    pills_left: Mapped[int | None] = mapped_column(Integer)
    pockets_used: Mapped[int | None] = mapped_column(Integer)
    strip_side: Mapped[str] = mapped_column(Text)
    confidence: Mapped[float] = mapped_column(Float)
    model_version: Mapped[str] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=text("now()"))

    snapshot: Mapped[DeviceSnapshot] = relationship(back_populates="readings")


class SyncDeletion(Base):  # migration 0010
    """A dose row that was deleted (schedule edited or archived), so offline apps drop it too. Written by
    a database trigger on dose_logs; read by GET /sync."""

    __tablename__ = "sync_deletions"
    __table_args__ = (
        CheckConstraint("entity = 'dose'::text", name="sync_deletions_entity_check"),
        Index("idx_sync_deletions_user", "user_id", "deleted_at"),
    )

    id: Mapped[int] = mapped_column(BigInteger, Identity(), primary_key=True)
    user_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), ForeignKey("users.id", ondelete="CASCADE"))
    entity: Mapped[str] = mapped_column(Text)
    entity_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True))
    deleted_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=text("clock_timestamp()")
    )


class CaregiverInvite(Base):  # migration 0011
    """A one-time code a patient gives a caregiver to link (POST /caregivers/accept). Only a keyed hash
    of the code is stored."""

    __tablename__ = "caregiver_invites"
    __table_args__ = (
        UniqueConstraint("code_hash", name="caregiver_invites_code_hash_key"),
        Index("idx_caregiver_invites_patient", "patient_id"),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), **UUID_PK)
    patient_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("users.id", ondelete="CASCADE")
    )
    code_hash: Mapped[str] = mapped_column(Text)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    used_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    used_by: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("users.id", ondelete="SET NULL")
    )
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=text("now()"))
