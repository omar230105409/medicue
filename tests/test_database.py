from sqlalchemy import text

from app.database import get_db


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
