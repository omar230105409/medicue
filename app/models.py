"""SQLAlchemy models that mirror db/mydb.sql plus the Alembic migrations on top of it.

The database is created by Alembic (0001 = the dump), never by Base.metadata.create_all().
Defaults are server_default so the model and the database agree.
"""

import uuid
from datetime import date, datetime, time
from typing import Any

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    Date,
    DateTime,
    ForeignKey,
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
        Index("idx_dose_logs_due", "scheduled_at", postgresql_where=text("status = 'pending'::text")),
        Index("idx_dose_logs_history", "schedule_id", text("scheduled_at DESC")),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), **UUID_PK)
    schedule_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("schedules.id", ondelete="CASCADE")
    )
    scheduled_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    taken_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    status: Mapped[str] = mapped_column(Text, server_default=text("'pending'"))
    source: Mapped[str | None] = mapped_column(Text)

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
            "'reminder_ignored'::text, 'sensor_error'::text])",
            name="device_events_type_check",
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

    device: Mapped[Device] = relationship(back_populates="events")
    matched_dose: Mapped[DoseLog | None] = relationship()
    schedule: Mapped[Schedule | None] = relationship()


class Caregiver(Base):
    __tablename__ = "caregivers"
    __table_args__ = (
        UniqueConstraint("patient_id", "caregiver_id", name="caregivers_patient_id_caregiver_id_key"),
        CheckConstraint("patient_id <> caregiver_id", name="caregivers_check"),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), **UUID_PK)
    patient_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("users.id", ondelete="CASCADE")
    )
    caregiver_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("users.id", ondelete="CASCADE")
    )
    notify_on_missed: Mapped[bool] = mapped_column(Boolean, server_default=text("true"))

    patient: Mapped[User] = relationship(foreign_keys=[patient_id])
    caregiver: Mapped[User] = relationship(foreign_keys=[caregiver_id])


class Notification(Base):
    __tablename__ = "notifications"
    __table_args__ = (
        CheckConstraint(
            "type = ANY (ARRAY['dose_due'::text, 'dose_missed'::text, 'low_supply'::text, "
            "'device_offline'::text, 'caregiver_missed'::text])",
            name="notifications_type_check",
        ),
        Index("idx_notifications_user", "user_id", text("created_at DESC")),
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

    user: Mapped[User] = relationship(back_populates="notifications", foreign_keys=[user_id])
    patient: Mapped[User | None] = relationship(foreign_keys=[patient_id])
