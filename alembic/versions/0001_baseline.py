"""Baseline: the schema from db/mydb.sql (pg_dump of the original database, schema only).

Running ``alembic upgrade head`` on an EMPTY database executes the dump (through
db/dump_loader.py, no psql needed) and produces exactly the dump's schema: the pg_trgm and
pgcrypto extensions, 12 tables, the medicine_catalog id sequence, constraints, indexes and
foreign keys. The loader skips only psql meta-commands, PG17+-only settings, the
search_path reset, OWNER TO statements, COMMENT ON EXTENSION and the empty COPY blocks
(see db/dump_loader.py for the exact rules).

Already restored db/mydb.sql with psql? Do NOT run this revision on top of it. Mark the
database as being at the baseline and continue from there:

    python -m alembic stamp 0001
    python -m alembic upgrade head

Downgrade drops the 12 tables and the sequence. The extensions are left installed (other
objects in the database may use them, and they are harmless).

Revision ID: 0001
Revises:
Create Date: 2026-11-22
"""

from collections.abc import Sequence

from alembic import context, op

from db.dump_loader import DEFAULT_DUMP_PATH, load_dump_statements

# revision identifiers, used by Alembic.
revision: str = "0001"
down_revision: str | Sequence[str] | None = None
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

# Child tables first so no DROP needs CASCADE.
TABLES_IN_DROP_ORDER = (
    "schedule_events",
    "notifications",
    "caregivers",
    "refresh_tokens",
    "user_settings",
    "dose_logs",
    "schedules",
    "slots",
    "medicines",
    "medicine_catalog",
    "devices",
    "users",
)


def upgrade() -> None:
    statements = load_dump_statements(DEFAULT_DUMP_PATH)
    if context.is_offline_mode():
        for statement in statements:
            op.execute(statement)
        return
    bind = op.get_bind()
    for statement in statements:
        # exec_driver_sql: the dump is sent as-is, no bind-parameter parsing of "::" casts.
        bind.exec_driver_sql(statement)


def downgrade() -> None:
    for table in TABLES_IN_DROP_ORDER:
        op.execute(f"DROP TABLE public.{table}")
    # Owned by medicine_catalog.id, so normally already gone with the table.
    op.execute("DROP SEQUENCE IF EXISTS public.medicine_catalog_id_seq")
