"""Caregiver invite codes (plan T2-5).

A patient creates a one-time code (shown as ABCD-EFGH, valid 48 hours) and gives it to the caregiver,
who enters it to link. Only a keyed hash of the code is stored, like password reset codes. Creating a
new code cancels the patient's older unused one. Adding a caregiver by email still works as before.

Revision ID: 0011
Revises: 0010
Create Date: 2026-12-09
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0011"
down_revision: str | Sequence[str] | None = "0010"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "caregiver_invites",
        sa.Column(
            "id", postgresql.UUID(as_uuid=True), server_default=sa.text("gen_random_uuid()"), primary_key=True
        ),
        sa.Column(
            "patient_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("users.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("code_hash", sa.Text(), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("used_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column(
            "used_by",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("users.id", ondelete="SET NULL"),
            nullable=True,
        ),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.UniqueConstraint("code_hash", name="caregiver_invites_code_hash_key"),
    )
    op.create_index("idx_caregiver_invites_patient", "caregiver_invites", ["patient_id"])
    op.execute('ALTER TABLE public."caregiver_invites" ENABLE ROW LEVEL SECURITY')


def downgrade() -> None:
    op.drop_index("idx_caregiver_invites_patient", table_name="caregiver_invites")
    op.drop_table("caregiver_invites")
