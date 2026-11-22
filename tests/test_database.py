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
