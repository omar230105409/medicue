"""Count failed pairing attempts so a bottle's 6-digit code can't be brute-forced.

* devices.pairing_failed_attempts  integer NOT NULL DEFAULT 0

After 5 wrong codes the code is cancelled; the bottle shows a new one (POST /device-api/pairing-code).

Revision ID: 0003
Revises: 0002
Create Date: 2026-11-22
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0003"
down_revision: str | Sequence[str] | None = "0002"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "devices",
        sa.Column("pairing_failed_attempts", sa.Integer(), server_default=sa.text("0"), nullable=False),
    )


def downgrade() -> None:
    op.drop_column("devices", "pairing_failed_attempts")
