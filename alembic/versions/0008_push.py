"""Phone push notifications through Firebase Cloud Messaging (plan T2-1, docs/PUSH.md).

* push_tokens: one row per phone (FCM registration token), owned by one user. The token is unique, so
  logging in as someone else on the same phone moves the row instead of copying it.
* notifications.pushed_at: when the push job handled the notification. Every existing notification is
  marked handled, so turning push on never sends old alerts. A partial index keeps the job's lookup of
  waiting notifications cheap.

Revision ID: 0008
Revises: 0007
Create Date: 2026-12-08
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0008"
down_revision: str | Sequence[str] | None = "0007"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "push_tokens",
        sa.Column(
            "id", postgresql.UUID(as_uuid=True), server_default=sa.text("gen_random_uuid()"), primary_key=True
        ),
        sa.Column(
            "user_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("users.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("token", sa.Text(), nullable=False),
        sa.Column("platform", sa.Text(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.Column(
            "last_seen_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False
        ),
        sa.UniqueConstraint("token", name="push_tokens_token_key"),
        sa.CheckConstraint(
            "platform = ANY (ARRAY['android'::text, 'ios'::text, 'web'::text])",
            name="push_tokens_platform_check",
        ),
    )
    op.create_index("idx_push_tokens_user", "push_tokens", ["user_id"])
    op.execute('ALTER TABLE public."push_tokens" ENABLE ROW LEVEL SECURITY')

    op.add_column("notifications", sa.Column("pushed_at", sa.DateTime(timezone=True), nullable=True))
    op.execute("UPDATE public.notifications SET pushed_at = created_at")
    op.create_index(
        "idx_notifications_unpushed",
        "notifications",
        ["created_at"],
        postgresql_where=sa.text("pushed_at IS NULL"),
    )


def downgrade() -> None:
    op.drop_index("idx_notifications_unpushed", table_name="notifications")
    op.drop_column("notifications", "pushed_at")
    op.drop_index("idx_push_tokens_user", table_name="push_tokens")
    op.drop_table("push_tokens")
