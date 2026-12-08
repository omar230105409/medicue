"""Turn on row-level security for every MediCue table (needed on Supabase).

Supabase publishes the `public` schema through its Data API (PostgREST), and the `anon` key used by
that API is public. With RLS off, anyone holding the key could read `users` (password hashes
included) or write doses. With RLS on and no policies, the API's `anon` and `authenticated` roles see
nothing, while the backend keeps full access: it connects as the table owner (`postgres`), which
RLS does not restrict.

On a plain PostgreSQL server this changes nothing for the backend, for the same reason.

Revision ID: 0004
Revises: 0003
Create Date: 2026-11-29
"""

from collections.abc import Sequence

from alembic import op

revision: str = "0004"
down_revision: str | Sequence[str] | None = "0003"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

TABLES = (
    "users",
    "user_settings",
    "refresh_tokens",
    "devices",
    "slots",
    "medicine_catalog",
    "medicines",
    "schedules",
    "dose_logs",
    "schedule_events",
    "caregivers",
    "notifications",
    "alembic_version",
)


def upgrade() -> None:
    for table in TABLES:
        op.execute(f'ALTER TABLE public."{table}" ENABLE ROW LEVEL SECURITY')


def downgrade() -> None:
    for table in TABLES:
        op.execute(f'ALTER TABLE public."{table}" DISABLE ROW LEVEL SECURITY')
