"""Bring the database schema up to date, one process at a time.

    python -m scripts.migrate

Hosting runs this once per release, before the new version starts (docs/DEPLOY.md). If two run at the
same moment, the second waits for the first and then finds nothing left to do, so they can't both change
the schema. After going back to an older release the database is newer than the code: then this changes
nothing and still succeeds, so the older release can start.

Uses DATABASE_URL. Supabase's transaction pooler (port 6543) is made for the app's short queries, not for
migrations, so for that port this connects to the session pooler instead: same address, port 5432.
"""

import sys
from pathlib import Path

from alembic import command
from alembic.config import Config
from alembic.runtime.migration import MigrationContext
from alembic.script import ScriptDirectory
from sqlalchemy import create_engine, pool, text
from sqlalchemy.engine import URL, make_url

from app.config import settings
from app.database import TRANSACTION_POOLER_PORT

ROOT = Path(__file__).resolve().parent.parent
SESSION_POOLER_PORT = 5432
LOCK = "medicue_migrations"


def migration_url(database_url: str) -> URL:
    """Where to run migrations for this DATABASE_URL."""
    url = make_url(database_url)
    return url.set(port=SESSION_POOLER_PORT) if url.port == TRANSACTION_POOLER_PORT else url


def migrate(database_url: str) -> bool:
    """`alembic upgrade head`, while holding a lock that only one process can have. False if the database
    is at a revision this code doesn't know (made by a newer release); nothing is changed then."""
    url = migration_url(database_url)
    config = Config(str(ROOT / "alembic.ini"))
    config.set_main_option("script_location", str(ROOT / "alembic"))
    config.set_main_option("sqlalchemy.url", url.render_as_string(hide_password=False).replace("%", "%%"))
    engine = create_engine(
        url, poolclass=pool.NullPool, connect_args={"connect_timeout": settings.db_connect_timeout}
    )
    # AUTOCOMMIT: the lock belongs to the connection, and waiting must not keep a transaction open.
    # Closing the connection releases it, also when a migration fails.
    with engine.connect().execution_options(isolation_level="AUTOCOMMIT") as connection:
        connection.execute(text("SELECT pg_advisory_lock(hashtext(:name))"), {"name": LOCK})
        current = set(MigrationContext.configure(connection).get_current_heads())
        known = {script.revision for script in ScriptDirectory.from_config(config).walk_revisions()}
        if not current <= known:
            return False
        command.upgrade(config, "head")
    return True


def main() -> int:
    url = migration_url(settings.database_url)
    print(f"Updating the database schema at {url.host}:{url.port or SESSION_POOLER_PORT} ...")
    if migrate(settings.database_url):
        print("The schema is up to date.")
    else:
        print("The database was updated by a newer release. Nothing was changed.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
