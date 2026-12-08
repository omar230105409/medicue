"""Test harness.

* Runs against TEST_DATABASE_URL (never the dev database). The schema is built once per
  test session with `alembic downgrade base` + `alembic upgrade head`, so tests always see
  db/mydb.sql plus every migration.
* Each test runs inside a transaction that is rolled back afterwards. The app's own
  commits become savepoints, so tests can't leak data into each other.
"""

import contextlib
from collections.abc import Iterator
from datetime import UTC, datetime
from pathlib import Path

import pytest
import time_machine
from sqlalchemy.engine import make_url

from app.config import settings

if not settings.test_database_url:
    raise RuntimeError("Set TEST_DATABASE_URL (see .env.example) before running the tests.")
if "test" not in (make_url(settings.test_database_url).database or ""):
    raise RuntimeError("TEST_DATABASE_URL must point at a database whose name contains 'test'.")

# Must happen before app.database is imported, because it builds the engine at import time.
settings.database_url = settings.test_database_url

from alembic import command  # noqa: E402
from alembic.config import Config  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402
from sqlalchemy.orm import Session  # noqa: E402

from app.core.rate_limit import limiter  # noqa: E402
from app.database import engine, get_db, get_session_factory  # noqa: E402
from app.main import app  # noqa: E402
from app.models import User  # noqa: E402
from app.schemas.auth import RegisterRequest  # noqa: E402
from app.services import auth_service  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent
PASSWORD = "correct-horse-42"
FROZEN_NOW = datetime(2026, 11, 26, 10, 0, tzinfo=UTC)  # a Thursday; 12:00 in Cairo


@pytest.fixture
def frozen_now() -> Iterator[datetime]:
    """Freeze the clock. List it FIRST in a test's arguments so login tokens are issued inside it."""
    with time_machine.travel(FROZEN_NOW, tick=False):
        yield FROZEN_NOW


def alembic_config() -> Config:
    """Alembic pointed at the test database."""
    cfg = Config(str(ROOT / "alembic.ini"))
    cfg.set_main_option("script_location", str(ROOT / "alembic"))
    cfg.set_main_option("sqlalchemy.url", settings.test_database_url.replace("%", "%%"))
    return cfg


@pytest.fixture(scope="session", autouse=True)
def database_schema() -> Iterator[None]:
    cfg = alembic_config()
    command.downgrade(cfg, "base")
    command.upgrade(cfg, "head")
    # Open the first pooled connection now, with the real clock: psycopg's connect timeout misfires
    # when a test that freezes the clock (frozen_now) is the first to connect.
    with engine.connect():
        pass
    yield


@pytest.fixture(autouse=True)
def no_rate_limits() -> Iterator[None]:
    """Tests log in hundreds of times from one address; rate limits are tested on their own."""
    limiter.enabled = False
    yield
    limiter.enabled = True
    limiter.reset()


@pytest.fixture
def db() -> Iterator[Session]:
    connection = engine.connect()
    outer = connection.begin()
    session = Session(bind=connection, join_transaction_mode="create_savepoint", expire_on_commit=False)
    try:
        yield session
    finally:
        session.close()
        outer.rollback()
        connection.close()


@pytest.fixture
def client(db: Session) -> Iterator[TestClient]:
    app.dependency_overrides[get_db] = lambda: db
    # Background tasks (e.g. forgot-password) use the same test session instead of opening their own.
    app.dependency_overrides[get_session_factory] = lambda: lambda: contextlib.nullcontext(db)
    with TestClient(app) as test_client:
        yield test_client
    app.dependency_overrides.clear()


def make_user(db: Session, email: str = "patient@example.com", role: int = 1, **extra) -> User:
    data = RegisterRequest(
        email=email, password=PASSWORD, full_name="Test User", role=role, consent=True, **extra
    )
    return auth_service.register_user(db, data)


@pytest.fixture
def user(db: Session) -> User:
    return make_user(db)


@pytest.fixture
def tokens(client: TestClient, user: User) -> dict:
    response = client.post("/api/v1/auth/login", json={"email": user.email, "password": PASSWORD})
    assert response.status_code == 200, response.text
    return response.json()


@pytest.fixture
def auth_headers(tokens: dict) -> dict[str, str]:
    return {"Authorization": f"Bearer {tokens['access_token']}"}
