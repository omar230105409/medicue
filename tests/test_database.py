from sqlalchemy import text

from app.config import settings
from app.database import engine_options, get_db


def test_get_db_yields_a_working_session_and_closes_it():
    gen = get_db()
    session = next(gen)
    assert session.execute(text("select 1")).scalar() == 1
    gen.close()  # runs the finally block, like FastAPI does after the request
    assert not session.in_transaction()


def test_sessions_use_utc(db):
    assert db.execute(text("show timezone")).scalar() == "UTC"
    assert db.execute(text("select now()")).scalar().utcoffset().total_seconds() == 0


def test_every_table_has_row_level_security(db):
    """On Supabase the public schema is reachable through its Data API with a public key; RLS
    with no policies keeps it out (migration 0004). A new table needs RLS in its own migration."""
    without_rls = db.scalars(
        text(
            "select c.relname from pg_class c join pg_namespace n on n.oid = c.relnamespace "
            "where n.nspname = 'public' and c.relkind = 'r' and not c.relrowsecurity order by 1"
        )
    ).all()
    assert without_rls == []


def test_the_backend_still_reads_and_writes_with_rls_on(db):
    """RLS doesn't limit the table owner, which is the role the backend connects as."""
    db.execute(text("insert into medicine_catalog (name) values ('RLS check')"))
    assert db.execute(text("select count(*) from medicine_catalog where name = 'RLS check'")).scalar() == 1


def test_background_tasks_get_their_own_session_factory():
    from app.database import SessionLocal, get_session_factory

    assert get_session_factory() is SessionLocal


# ---------------------------------------------------------------- engine settings

SESSION_POOLER = "postgresql+psycopg://u:p@aws-1-eu-west-1.pooler.supabase.com:5432/postgres?sslmode=require"
TRANSACTION_POOLER = (
    "postgresql+psycopg://u:p@aws-1-eu-west-1.pooler.supabase.com:6543/postgres?sslmode=require"
)


def test_pools_are_bounded_and_fail_fast():
    options = engine_options(SESSION_POOLER)
    assert options["pool_size"] == settings.db_pool_size
    assert options["max_overflow"] == settings.db_max_overflow
    assert options["pool_timeout"] == settings.db_pool_timeout
    assert options["connect_args"]["connect_timeout"] == settings.db_connect_timeout
    assert options["connect_args"]["options"] == "-c timezone=UTC"


def test_session_pooler_and_local_keep_prepared_statements():
    assert "prepare_threshold" not in engine_options(SESSION_POOLER)["connect_args"]
    local = "postgresql+psycopg://postgres:postgres@localhost:5433/medicue_test"
    assert "prepare_threshold" not in engine_options(local)["connect_args"]


def test_transaction_pooler_turns_prepared_statements_off():
    assert engine_options(TRANSACTION_POOLER)["connect_args"]["prepare_threshold"] is None
