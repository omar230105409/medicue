from collections.abc import Callable, Iterator
from contextlib import AbstractContextManager
from typing import Any

from sqlalchemy import create_engine
from sqlalchemy.engine import make_url
from sqlalchemy.orm import DeclarativeBase, Session, sessionmaker

from app.config import settings

# Supabase's transaction pooler (Supavisor, port 6543): many clients share a few server connections, one
# transaction at a time.
TRANSACTION_POOLER_PORT = 6543


def engine_options(database_url: str) -> dict[str, Any]:
    """Keyword arguments for create_engine for this database URL."""
    # Every session runs in UTC, so timestamps leave the API as ...Z / +00:00 whatever the server's zone is.
    connect_args: dict[str, Any] = {
        "options": "-c timezone=UTC",
        "connect_timeout": settings.db_connect_timeout,
    }
    if make_url(database_url).port == TRANSACTION_POOLER_PORT:
        # The next transaction may run on another server connection, where a statement psycopg prepared
        # earlier doesn't exist. Jobs only use transaction-scoped advisory locks, which work here.
        connect_args["prepare_threshold"] = None
    return {
        "pool_pre_ping": True,
        "pool_size": settings.db_pool_size,
        "max_overflow": settings.db_max_overflow,
        "pool_timeout": settings.db_pool_timeout,
        "pool_recycle": settings.db_pool_recycle_seconds,
        "connect_args": connect_args,
    }


engine = create_engine(settings.database_url, **engine_options(settings.database_url))
SessionLocal = sessionmaker(bind=engine, autoflush=False, expire_on_commit=False)


class Base(DeclarativeBase):
    pass


def get_db() -> Iterator[Session]:
    """FastAPI dependency: one session per request, always closed afterwards."""
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()


def get_session_factory() -> Callable[[], AbstractContextManager[Session]]:
    """FastAPI dependency for work that runs after the response (background tasks), which must open its
    own session because the request's session is closed by then. Tests override it."""
    return SessionLocal
