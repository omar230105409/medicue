"""Slot positions: where the drawer's slots are in one bottle's photos.

The printed drawer (drawer-v2) has walls too thin for the corner markers of drawer-v1. The owner marks the
slots once on a test photo in the app instead (Camera test > Set slot positions), and they are kept here.
Null: not marked yet.

Row-level security is already on the devices table (0004).

Revision ID: 0013
Revises: 0012
Create Date: 2026-12-31
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0013"
down_revision: str | Sequence[str] | None = "0012"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("devices", sa.Column("slot_positions", postgresql.JSONB(), nullable=True))


def downgrade() -> None:
    op.drop_column("devices", "slot_positions")
