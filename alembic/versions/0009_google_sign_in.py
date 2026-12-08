"""Sign in with Google: users.google_sub.

The `sub` claim of a Google ID token is the Google account's permanent id (the email can change). It is
stored the first time a user signs in with Google; later sign-ins find the account by it. Unique, so one
Google account belongs to one MediCue account. NULL for users who never used Google.

Revision ID: 0009
Revises: 0008
Create Date: 2026-12-09
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0009"
down_revision: str | Sequence[str] | None = "0008"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("users", sa.Column("google_sub", sa.Text(), nullable=True))
    op.create_unique_constraint("users_google_sub_key", "users", ["google_sub"])


def downgrade() -> None:
    op.drop_constraint("users_google_sub_key", "users", type_="unique")
    op.drop_column("users", "google_sub")
