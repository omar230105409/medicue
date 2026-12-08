"""Offline sync and snooze from the app (plan T2-5).

* updated_at on medicines, schedules and dose_logs, set by a trigger on every real change, so
  GET /sync?since= can return just what changed. Existing rows get the migration time.
* sync_deletions: dose rows that were deleted (a schedule edit or archive replaces its future pending
  doses), so the app can drop them too. Filled by a statement-level trigger; the owner is found
  through the schedule. Rows older than the sync limit are pruned by the API.
* dose_logs.snooze_count / snoozed_until: the patient snoozed the reminder in the app.
* dose_logs.client_event_id: the id the app gave its last take/skip/snooze, so an action retried after
  a lost connection is applied once.

Revision ID: 0010
Revises: 0009
Create Date: 2026-12-09
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0010"
down_revision: str | Sequence[str] | None = "0009"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

TABLES = ("medicines", "schedules", "dose_logs")


def upgrade() -> None:
    op.execute(
        """
        CREATE FUNCTION public.medicue_set_updated_at() RETURNS trigger
        LANGUAGE plpgsql SET search_path = '' AS $$
        BEGIN
            NEW.updated_at := clock_timestamp();
            RETURN NEW;
        END;
        $$
        """
    )
    for table in TABLES:
        op.add_column(
            table,
            sa.Column(
                "updated_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False
            ),
        )
        op.execute(
            f"CREATE TRIGGER {table}_set_updated_at BEFORE UPDATE ON public.{table} "
            f"FOR EACH ROW WHEN (OLD IS DISTINCT FROM NEW) EXECUTE FUNCTION public.medicue_set_updated_at()"
        )
    op.create_index("idx_dose_logs_updated", "dose_logs", ["updated_at"])
    op.create_index("idx_medicines_user_updated", "medicines", ["user_id", "updated_at"])

    op.create_table(
        "sync_deletions",
        sa.Column("id", sa.BigInteger(), sa.Identity(), primary_key=True),
        sa.Column(
            "user_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("users.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("entity", sa.Text(), nullable=False),
        sa.Column("entity_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column(
            "deleted_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("clock_timestamp()"),
            nullable=False,
        ),
        sa.CheckConstraint("entity = 'dose'::text", name="sync_deletions_entity_check"),
    )
    op.create_index("idx_sync_deletions_user", "sync_deletions", ["user_id", "deleted_at"])
    op.execute('ALTER TABLE public."sync_deletions" ENABLE ROW LEVEL SECURITY')
    op.execute(
        """
        CREATE FUNCTION public.medicue_record_dose_deletions() RETURNS trigger
        LANGUAGE plpgsql SET search_path = '' AS $$
        BEGIN
            INSERT INTO public.sync_deletions (user_id, entity, entity_id)
            SELECT m.user_id, 'dose', d.id
            FROM deleted_doses d
            JOIN public.schedules s ON s.id = d.schedule_id
            JOIN public.medicines m ON m.id = s.medicine_id;
            RETURN NULL;
        END;
        $$
        """
    )
    op.execute(
        "CREATE TRIGGER dose_logs_record_deletions AFTER DELETE ON public.dose_logs "
        "REFERENCING OLD TABLE AS deleted_doses FOR EACH STATEMENT "
        "EXECUTE FUNCTION public.medicue_record_dose_deletions()"
    )

    op.add_column(
        "dose_logs", sa.Column("snooze_count", sa.Integer(), server_default=sa.text("0"), nullable=False)
    )
    op.add_column("dose_logs", sa.Column("snoozed_until", sa.DateTime(timezone=True), nullable=True))
    op.add_column("dose_logs", sa.Column("client_event_id", postgresql.UUID(as_uuid=True), nullable=True))
    op.create_unique_constraint("dose_logs_client_event_id_key", "dose_logs", ["client_event_id"])


def downgrade() -> None:
    op.drop_constraint("dose_logs_client_event_id_key", "dose_logs", type_="unique")
    op.drop_column("dose_logs", "client_event_id")
    op.drop_column("dose_logs", "snoozed_until")
    op.drop_column("dose_logs", "snooze_count")

    op.execute("DROP TRIGGER dose_logs_record_deletions ON public.dose_logs")
    op.execute("DROP FUNCTION public.medicue_record_dose_deletions()")
    op.drop_index("idx_sync_deletions_user", table_name="sync_deletions")
    op.drop_table("sync_deletions")

    op.drop_index("idx_medicines_user_updated", table_name="medicines")
    op.drop_index("idx_dose_logs_updated", table_name="dose_logs")
    for table in TABLES:
        op.execute(f"DROP TRIGGER {table}_set_updated_at ON public.{table}")
        op.drop_column(table, "updated_at")
    op.execute("DROP FUNCTION public.medicue_set_updated_at()")
