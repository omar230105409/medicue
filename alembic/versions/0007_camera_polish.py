"""Camera polish on top of 0006 (docs/CAMERA_VISION_PLAN.md).

* notifications.details (JSONB, nullable): extra facts for a notification's text. wrong_slot stores the
  medicine that is due instead: {"due_medicine_name": "Glucophage", "due_slot_number": 1}.
* device_snapshots.claimed_at: when the worker last marked the photo 'processing'. The claim is committed
  before the photo is read, so a photo whose worker died stays 'processing' and is reclaimed after a few
  minutes (camera_service.reclaim_stuck).
* Backfill: every drawer opening older than 10 minutes without a "decided" marker (camera_error with no
  slot at the opening's time) gets one. Openings stored with CAMERA_MODE off or shadow were decided by the
  drawer rule but had no marker, so switching CAMERA_MODE to on would have let drawer_fallback decide them
  again. From now on event_service writes the marker itself. The downgrade keeps these rows: they are
  valid 0006 events.

Row-level security is already on both tables (0004, 0006).

Revision ID: 0007
Revises: 0006
Create Date: 2026-11-29
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0007"
down_revision: str | Sequence[str] | None = "0006"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("notifications", sa.Column("details", postgresql.JSONB(), nullable=True))
    op.add_column("device_snapshots", sa.Column("claimed_at", sa.DateTime(timezone=True), nullable=True))
    op.execute(
        """
        INSERT INTO public.schedule_events (device_id, slot_number, type, occurred_at)
        SELECT opening.device_id, NULL, 'camera_error', opening.occurred_at
        FROM public.schedule_events AS opening
        WHERE opening.type = 'drawer_opened'
          AND opening.occurred_at < now() - interval '10 minutes'
        ON CONFLICT ON CONSTRAINT device_events_device_id_slot_number_type_occurred_at_key DO NOTHING
        """
    )


def downgrade() -> None:
    op.drop_column("device_snapshots", "claimed_at")
    op.drop_column("notifications", "details")
