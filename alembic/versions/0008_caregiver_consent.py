"""Caregiver consent: a caregiver must accept an invite before they can see a patient's doses.

* caregivers.status ('pending' | 'accepted'). Every link that exists before this migration becomes
  'accepted', so nobody loses access. Links made by POST /caregivers from now on start 'pending'.
* caregivers.created_at (when the invite was sent) and caregivers.accepted_at.
* Two notification types: caregiver_invite (to the invited caregiver) and caregiver_accepted (to the
  patient, once the caregiver accepts).

Declining an invite deletes the row (DELETE /caregivers/{link_id}), so the patient may invite again.
Row-level security is already on the caregivers table (0004).

Revision ID: 0008
Revises: 0007
Create Date: 2026-12-16
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0008"
down_revision: str | Sequence[str] | None = "0007"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

OLD_NOTIFICATION_TYPES = (
    "dose_due",
    "dose_missed",
    "low_supply",
    "device_offline",
    "caregiver_missed",
    "dose_unconfirmed",
    "wrong_slot",
    "strip_unreadable",
    "possible_double_dose",
)
NEW_NOTIFICATION_TYPES = ("caregiver_invite", "caregiver_accepted")


def _replace_notification_check(values: Sequence[str]) -> None:
    array = "ARRAY[" + ", ".join(f"'{v}'::text" for v in values) + "]"
    op.execute(
        "ALTER TABLE public.notifications DROP CONSTRAINT notifications_type_check, "
        f"ADD CONSTRAINT notifications_type_check CHECK (type = ANY ({array}))"
    )


def upgrade() -> None:
    op.add_column(
        "caregivers",
        sa.Column("status", sa.Text(), server_default=sa.text("'accepted'::text"), nullable=False),
    )
    op.create_check_constraint(
        "caregivers_status_check", "caregivers", "status = ANY (ARRAY['pending'::text, 'accepted'::text])"
    )
    op.add_column(
        "caregivers",
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=True),
    )
    op.add_column("caregivers", sa.Column("accepted_at", sa.DateTime(timezone=True), nullable=True))
    _replace_notification_check(OLD_NOTIFICATION_TYPES + NEW_NOTIFICATION_TYPES)


def downgrade() -> None:
    # A database without the status column treats every link as accepted, so pending invites are
    # removed rather than turned into links the caregiver never agreed to.
    op.execute("DELETE FROM public.caregivers WHERE status = 'pending'")
    op.execute("DELETE FROM public.notifications WHERE type IN ('caregiver_invite', 'caregiver_accepted')")
    _replace_notification_check(OLD_NOTIFICATION_TYPES)
    op.drop_column("caregivers", "accepted_at")
    op.drop_column("caregivers", "created_at")
    op.drop_constraint("caregivers_status_check", "caregivers", type_="check")
    op.drop_column("caregivers", "status")
