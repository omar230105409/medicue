"""Bottle camera, option B (docs/CAMERA_VISION_PLAN.md): one camera on top of a drawer with 4 slots of
blister strips. The bottle uploads one photo after every drawer close; the worker counts the pills left in
each slot on the server.

* device_snapshots (new): one row per uploaded photo. The JPEG itself lives in storage (local disk or a
  private Supabase Storage bucket), never in Postgres. Unique (device_id, capture_id) makes resends safe.
* camera_readings (new): one row per photo and slot: pills left, used pockets, which side of the strip
  faces up, confidence and model version. pills_left is NULL when the slot couldn't be read.
* schedule_events: new types drawer_opened / drawer_closed (sent by the bottle, no slot number) and
  pill_removed / intake_not_seen / strip_unreadable / camera_error (written by the worker), plus
  confidence, pills_seen and reading_id.
* dose_logs: verified_by (camera / device / app / auto), confidence, needs_confirmation.
* notifications: new types dose_unconfirmed, wrong_slot, strip_unreadable, possible_double_dose.
* devices: hardware_version (picks the drawer layout), camera_enabled.
* users: photo_consent_at (photos are health data under Law 151/2020; no consent, no camera).
* Row-level security on both new tables (see migration 0004).

The downgrade deletes rows that use the new event and notification types before restoring the old
CHECK constraints.

Revision ID: 0006
Revises: 0005
Create Date: 2026-11-29
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0006"
down_revision: str | Sequence[str] | None = "0005"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

OLD_EVENT_TYPES = ("slot_opened", "slot_closed", "reminder_started", "reminder_ignored", "sensor_error")
NEW_EVENT_TYPES = (
    "drawer_opened",
    "drawer_closed",
    "pill_removed",
    "intake_not_seen",
    "strip_unreadable",
    "camera_error",
)
OLD_NOTIFICATION_TYPES = ("dose_due", "dose_missed", "low_supply", "device_offline", "caregiver_missed")
NEW_NOTIFICATION_TYPES = ("dose_unconfirmed", "wrong_slot", "strip_unreadable", "possible_double_dose")


def _any(values: Sequence[str]) -> str:
    return "ARRAY[" + ", ".join(f"'{v}'::text" for v in values) + "]"


def _replace_check(table: str, name: str, column: str, values: Sequence[str]) -> None:
    # One ALTER TABLE so the table is never without the constraint.
    op.execute(
        f"ALTER TABLE public.{table} DROP CONSTRAINT {name}, "
        f"ADD CONSTRAINT {name} CHECK ({column} = ANY ({_any(values)}))"
    )


def upgrade() -> None:
    op.add_column("users", sa.Column("photo_consent_at", sa.DateTime(timezone=True), nullable=True))

    op.add_column(
        "devices",
        sa.Column("hardware_version", sa.Text(), server_default=sa.text("'drawer-v1'"), nullable=False),
    )
    op.add_column(
        "devices", sa.Column("camera_enabled", sa.Boolean(), server_default=sa.text("true"), nullable=False)
    )

    op.create_table(
        "device_snapshots",
        sa.Column(
            "id", postgresql.UUID(as_uuid=True), server_default=sa.text("gen_random_uuid()"), nullable=False
        ),
        sa.Column("device_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("user_id", postgresql.UUID(as_uuid=True), nullable=True),  # bottle owner at upload time
        sa.Column("capture_id", sa.Text(), nullable=False),
        sa.Column("captured_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("received_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.Column("trigger", sa.Text(), nullable=False),
        sa.Column("storage_key", sa.Text(), nullable=False),
        sa.Column("size_bytes", sa.Integer(), nullable=False),
        sa.Column("sha256", sa.Text(), nullable=False),
        sa.Column("status", sa.Text(), server_default=sa.text("'queued'"), nullable=False),
        sa.Column("attempts", sa.Integer(), server_default=sa.text("0"), nullable=False),
        sa.Column("last_error", sa.Text(), nullable=True),
        sa.Column("processed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("deleted_at", sa.DateTime(timezone=True), nullable=True),
        sa.ForeignKeyConstraint(["device_id"], ["devices.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["user_id"], ["users.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("device_id", "capture_id", name="device_snapshots_device_id_capture_id_key"),
        sa.CheckConstraint(
            "trigger = ANY (ARRAY['drawer_closed'::text, 'data_collection'::text])",
            name="device_snapshots_trigger_check",
        ),
        sa.CheckConstraint(
            "status = ANY (ARRAY['queued'::text, 'processing'::text, 'done'::text, 'failed'::text, "
            "'deleted'::text])",
            name="device_snapshots_status_check",
        ),
        sa.CheckConstraint("size_bytes > 0", name="device_snapshots_size_bytes_check"),
    )
    op.create_index(
        "idx_device_snapshots_queued",
        "device_snapshots",
        ["received_at"],
        postgresql_where=sa.text("status = 'queued'::text"),
    )
    op.create_index(
        "idx_device_snapshots_device", "device_snapshots", ["device_id", sa.text("captured_at DESC")]
    )
    op.create_index("idx_device_snapshots_user", "device_snapshots", ["user_id"])

    op.create_table(
        "camera_readings",
        sa.Column(
            "id", postgresql.UUID(as_uuid=True), server_default=sa.text("gen_random_uuid()"), nullable=False
        ),
        sa.Column("snapshot_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("device_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("slot_number", sa.Integer(), nullable=False),
        sa.Column("pills_left", sa.Integer(), nullable=True),
        sa.Column("pockets_used", sa.Integer(), nullable=True),
        sa.Column("strip_side", sa.Text(), nullable=False),
        sa.Column("confidence", sa.Float(), nullable=False),
        sa.Column("model_version", sa.Text(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.ForeignKeyConstraint(["snapshot_id"], ["device_snapshots.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["device_id"], ["devices.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("snapshot_id", "slot_number", name="camera_readings_snapshot_id_slot_number_key"),
        sa.CheckConstraint("slot_number >= 1", name="camera_readings_slot_number_check"),
        sa.CheckConstraint("pills_left IS NULL OR pills_left >= 0", name="camera_readings_pills_left_check"),
        sa.CheckConstraint(
            "pockets_used IS NULL OR pockets_used >= 0", name="camera_readings_pockets_used_check"
        ),
        sa.CheckConstraint(
            "strip_side = ANY (ARRAY['front'::text, 'back'::text, 'mixed'::text, 'none'::text])",
            name="camera_readings_strip_side_check",
        ),
        sa.CheckConstraint("confidence >= 0 AND confidence <= 1", name="camera_readings_confidence_check"),
    )
    op.create_index(
        "idx_camera_readings_slot",
        "camera_readings",
        ["device_id", "slot_number", sa.text("created_at DESC")],
    )

    op.add_column("schedule_events", sa.Column("confidence", sa.Float(), nullable=True))
    op.add_column("schedule_events", sa.Column("pills_seen", sa.Integer(), nullable=True))
    op.add_column("schedule_events", sa.Column("reading_id", postgresql.UUID(as_uuid=True), nullable=True))
    op.create_foreign_key(
        "schedule_events_reading_id_fkey",
        "schedule_events",
        "camera_readings",
        ["reading_id"],
        ["id"],
        ondelete="SET NULL",
    )
    _replace_check("schedule_events", "device_events_type_check", "type", OLD_EVENT_TYPES + NEW_EVENT_TYPES)

    op.add_column("dose_logs", sa.Column("verified_by", sa.Text(), nullable=True))
    op.add_column("dose_logs", sa.Column("confidence", sa.Float(), nullable=True))
    op.add_column(
        "dose_logs",
        sa.Column("needs_confirmation", sa.Boolean(), server_default=sa.text("false"), nullable=False),
    )
    op.create_check_constraint(
        "dose_logs_verified_by_check",
        "dose_logs",
        "verified_by IS NULL OR verified_by = ANY (ARRAY['camera'::text, 'device'::text, 'app'::text, "
        "'auto'::text])",
    )

    _replace_check(
        "notifications", "notifications_type_check", "type", OLD_NOTIFICATION_TYPES + NEW_NOTIFICATION_TYPES
    )

    op.execute('ALTER TABLE public."device_snapshots" ENABLE ROW LEVEL SECURITY')
    op.execute('ALTER TABLE public."camera_readings" ENABLE ROW LEVEL SECURITY')


def downgrade() -> None:
    op.execute(f"DELETE FROM public.notifications WHERE type = ANY ({_any(NEW_NOTIFICATION_TYPES)})")
    _replace_check("notifications", "notifications_type_check", "type", OLD_NOTIFICATION_TYPES)

    op.drop_constraint("dose_logs_verified_by_check", "dose_logs", type_="check")
    op.drop_column("dose_logs", "needs_confirmation")
    op.drop_column("dose_logs", "confidence")
    op.drop_column("dose_logs", "verified_by")

    op.execute(f"DELETE FROM public.schedule_events WHERE type = ANY ({_any(NEW_EVENT_TYPES)})")
    _replace_check("schedule_events", "device_events_type_check", "type", OLD_EVENT_TYPES)
    op.drop_constraint("schedule_events_reading_id_fkey", "schedule_events", type_="foreignkey")
    op.drop_column("schedule_events", "reading_id")
    op.drop_column("schedule_events", "pills_seen")
    op.drop_column("schedule_events", "confidence")

    op.drop_index("idx_camera_readings_slot", table_name="camera_readings")
    op.drop_table("camera_readings")
    op.drop_index("idx_device_snapshots_user", table_name="device_snapshots")
    op.drop_index("idx_device_snapshots_device", table_name="device_snapshots")
    op.drop_index("idx_device_snapshots_queued", table_name="device_snapshots")
    op.drop_table("device_snapshots")

    op.drop_column("devices", "camera_enabled")
    op.drop_column("devices", "hardware_version")
    op.drop_column("users", "photo_consent_at")
