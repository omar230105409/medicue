"""Term 1 fixes: consent timestamp, medicine archiving, de-duplicate events with no slot.

* users.consent_accepted_at      timestamptz NULL
* medicines.is_active            boolean NOT NULL DEFAULT true
* medicines.archived_at          timestamptz NULL
* schedule_events unique key device_events_device_id_slot_number_type_occurred_at_key on
  (device_id, slot_number, type, occurred_at) becomes NULLS NOT DISTINCT, so two events with
  slot_number NULL and the same device/type/time are duplicates. Needs PostgreSQL 15+.
  The upgrade fails if the table already holds such duplicates; delete them first.

Revision ID: 0002
Revises: 0001
Create Date: 2026-11-22
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = "0002"
down_revision: str | Sequence[str] | None = "0001"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

EVENTS_UNIQUE = "device_events_device_id_slot_number_type_occurred_at_key"
EVENTS_UNIQUE_COLUMNS = "device_id, slot_number, type, occurred_at"


def upgrade() -> None:
    op.add_column("users", sa.Column("consent_accepted_at", sa.DateTime(timezone=True), nullable=True))

    op.add_column(
        "medicines",
        sa.Column("is_active", sa.Boolean(), server_default=sa.text("true"), nullable=False),
    )
    op.add_column("medicines", sa.Column("archived_at", sa.DateTime(timezone=True), nullable=True))

    # One ALTER TABLE so the table is never without the constraint.
    op.execute(
        f"ALTER TABLE public.schedule_events "
        f"DROP CONSTRAINT {EVENTS_UNIQUE}, "
        f"ADD CONSTRAINT {EVENTS_UNIQUE} UNIQUE NULLS NOT DISTINCT ({EVENTS_UNIQUE_COLUMNS})"
    )


def downgrade() -> None:
    op.execute(
        f"ALTER TABLE public.schedule_events "
        f"DROP CONSTRAINT {EVENTS_UNIQUE}, "
        f"ADD CONSTRAINT {EVENTS_UNIQUE} UNIQUE ({EVENTS_UNIQUE_COLUMNS})"
    )

    op.drop_column("medicines", "archived_at")
    op.drop_column("medicines", "is_active")

    op.drop_column("users", "consent_accepted_at")
