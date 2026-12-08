"""Password reset codes, so "Forgot password" works (the code is sent by email through Brevo).

* password_reset_codes: one row per code sent. Only a hash of the 6-digit code is stored. A code
  expires after a few minutes, is used once, and is burnt after too many wrong guesses.
* Row-level security is enabled on the new table, like on every other table (migration 0004).

Revision ID: 0005
Revises: 0004
Create Date: 2026-11-29
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0005"
down_revision: str | Sequence[str] | None = "0004"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "password_reset_codes",
        sa.Column(
            "id", postgresql.UUID(as_uuid=True), server_default=sa.text("gen_random_uuid()"), nullable=False
        ),
        sa.Column("user_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("code_hash", sa.Text(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("used_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("failed_attempts", sa.Integer(), server_default=sa.text("0"), nullable=False),
        sa.ForeignKeyConstraint(["user_id"], ["users.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        "idx_password_reset_codes_user", "password_reset_codes", ["user_id", sa.text("created_at DESC")]
    )
    op.execute('ALTER TABLE public."password_reset_codes" ENABLE ROW LEVEL SECURITY')


def downgrade() -> None:
    op.drop_index("idx_password_reset_codes_user", table_name="password_reset_codes")
    op.drop_table("password_reset_codes")
