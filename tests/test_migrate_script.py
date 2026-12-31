"""scripts/migrate.py: the schema update hosting runs before each release."""

import os
import subprocess
import sys

import pytest
from alembic import command
from alembic.script import ScriptDirectory
from sqlalchemy import text

from app.config import settings
from app.database import engine
from scripts import migrate
from tests.conftest import ROOT, alembic_config

POOLER = "postgresql+psycopg://postgres.ref:p%40ss@aws-1-eu-west-1.pooler.supabase.com"


def current_revision() -> str:
    with engine.connect() as connection:
        return connection.scalar(text("SELECT version_num FROM alembic_version"))


def head() -> str:
    return ScriptDirectory.from_config(alembic_config()).get_current_head()


@pytest.fixture
def empty_schema():
    """The database before its first migration; back at head afterwards."""
    engine.dispose()
    command.downgrade(alembic_config(), "base")
    yield
    command.upgrade(alembic_config(), "head")


def test_transaction_pooler_is_swapped_for_the_session_pooler():
    url = migrate.migration_url(f"{POOLER}:6543/postgres?sslmode=require")
    assert url.render_as_string(hide_password=False) == f"{POOLER}:5432/postgres?sslmode=require"


@pytest.mark.parametrize("port", [5432, 5433])
def test_other_databases_are_used_as_they_are(port):
    url = f"postgresql+psycopg://postgres@localhost:{port}/medicue"
    assert migrate.migration_url(url).render_as_string() == url


def test_two_services_starting_together_migrate_once(empty_schema):
    env = {**os.environ, "DATABASE_URL": settings.test_database_url}
    runs = [
        subprocess.Popen(
            [sys.executable, "-m", "scripts.migrate"],
            cwd=ROOT,
            env=env,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
        )
        for _ in range(2)
    ]
    results = [run.communicate(timeout=60) for run in runs]

    assert [run.returncode for run in runs] == [0, 0], results
    assert current_revision() == head()
    assert sorted("Running upgrade" in err for _, err in results) == [False, True]


def test_main_says_where_and_never_shows_the_password(monkeypatch, capsys):
    called = []
    monkeypatch.setattr(migrate, "migrate", lambda url: called.append(url) or True)
    monkeypatch.setattr(settings, "database_url", f"{POOLER}:6543/postgres")
    assert migrate.main() == 0
    out = capsys.readouterr().out
    assert "pooler.supabase.com:5432" in out
    assert "p%40ss" not in out and "p@ss" not in out
    assert called == [f"{POOLER}:6543/postgres"]


def test_running_it_again_changes_nothing():
    before = current_revision()
    migrate.migrate(settings.test_database_url)
    assert current_revision() == before == head()


def test_a_database_from_a_newer_release_is_left_alone(monkeypatch, capsys):
    """Going back to an older release must not fail because it doesn't know the newest revision."""
    before = current_revision()
    with engine.begin() as connection:
        connection.execute(text("UPDATE alembic_version SET version_num = '9999'"))
    try:
        monkeypatch.setattr(settings, "database_url", settings.test_database_url)
        assert migrate.main() == 0
        assert "newer release" in capsys.readouterr().out
        assert current_revision() == "9999"
    finally:
        with engine.begin() as connection:
            connection.execute(text("UPDATE alembic_version SET version_num = :v"), {"v": before})
