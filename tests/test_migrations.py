"""Migrations that change a database already in use: up, down and back up on the test database.

These tests commit for real (Alembic uses its own connection), so they clean up after themselves and
always leave the schema at head.
"""

from collections.abc import Iterator

import pytest
from alembic import command
from sqlalchemy import inspect, text

from app.database import engine
from tests.conftest import alembic_config

SERIAL = "MC-MIGRATION-TEST"


def columns(table: str) -> set[str]:
    return {column["name"] for column in inspect(engine).get_columns(table)}


@pytest.fixture
def at_0006() -> Iterator[None]:
    cfg = alembic_config()
    command.downgrade(cfg, "0006")
    try:
        yield
    finally:
        command.upgrade(cfg, "head")
        with engine.begin() as connection:
            connection.execute(text("DELETE FROM devices WHERE serial_number = :serial"), {"serial": SERIAL})


def test_0007_adds_columns_backfills_markers_and_downgrades(at_0006) -> None:
    assert "details" not in columns("notifications")
    assert "claimed_at" not in columns("device_snapshots")
    with engine.begin() as connection:
        device_id = connection.scalar(
            text(
                "INSERT INTO devices (serial_number, device_secret_hash) VALUES (:serial, 'x') RETURNING id"
            ),
            {"serial": SERIAL},
        )
        insert = text(
            "INSERT INTO schedule_events (device_id, type, occurred_at) VALUES (:device, :type, :at) "
            "RETURNING occurred_at"
        )
        opened = [  # the last one may still be waiting for its photo
            connection.scalar(
                insert.bindparams(at=connection.scalar(text(f"SELECT now() - interval '{age}'"))),
                {"device": device_id, "type": "drawer_opened"},
            )
            for age in ("1 day", "2 hours", "1 minute")
        ]
        # Already decided: the backfill must not add a second marker.
        connection.execute(insert, {"device": device_id, "type": "camera_error", "at": opened[0]})

    cfg = alembic_config()
    command.upgrade(cfg, "0007")
    assert "details" in columns("notifications")
    assert "claimed_at" in columns("device_snapshots")
    with engine.connect() as connection:
        openings, markers = connection.execute(
            text(
                "SELECT count(*) FILTER (WHERE type = 'drawer_opened'), count(*) FILTER (WHERE type = "
                "'camera_error' AND slot_number IS NULL AND occurred_at < now() - interval '10 minutes') "
                "FROM schedule_events WHERE device_id = :device"
            ),
            {"device": device_id},
        ).one()
        unmarked = connection.scalar(
            text(
                "SELECT count(*) FROM schedule_events AS opening WHERE opening.device_id = :device AND "
                "opening.type = 'drawer_opened' AND NOT EXISTS (SELECT 1 FROM schedule_events AS marker "
                "WHERE marker.device_id = opening.device_id AND marker.type = 'camera_error' AND "
                "marker.occurred_at = opening.occurred_at)"
            ),
            {"device": device_id},
        )
    assert (openings, markers, unmarked) == (3, 2, 1)  # only the opening of a minute ago is left open

    command.downgrade(cfg, "0006")
    assert "details" not in columns("notifications")
    assert "claimed_at" not in columns("device_snapshots")


def test_0009_adds_and_removes_google_sub() -> None:
    cfg = alembic_config()
    command.downgrade(cfg, "0008")
    try:
        assert "google_sub" not in columns("users")
    finally:
        command.upgrade(cfg, "head")
    assert "google_sub" in columns("users")
    unique = {tuple(c["column_names"]) for c in inspect(engine).get_unique_constraints("users")}
    assert ("google_sub",) in unique


def test_0010_and_0011_add_and_remove_sync_snooze_and_invites() -> None:
    cfg = alembic_config()
    command.downgrade(cfg, "0009")
    try:
        assert "updated_at" not in columns("dose_logs")
        assert "snooze_count" not in columns("dose_logs")
        assert not {"sync_deletions", "caregiver_invites"} & set(inspect(engine).get_table_names())
    finally:
        command.upgrade(cfg, "head")
    assert {"updated_at", "snooze_count", "snoozed_until", "client_event_id"} <= columns("dose_logs")
    assert "updated_at" in columns("medicines") and "updated_at" in columns("schedules")
    assert {"sync_deletions", "caregiver_invites"} <= set(inspect(engine).get_table_names())


def test_models_match_the_migrations() -> None:
    """The migrations at head build exactly what app/models.py declares (what `alembic check` tests).

    Catches an index or column added in a migration but not in the models, or the other way round.
    """
    from alembic.autogenerate import compare_metadata
    from alembic.migration import MigrationContext

    from app.models import Base

    with engine.connect() as connection:
        diff = compare_metadata(MigrationContext.configure(connection), Base.metadata)
    assert diff == []


def test_0013_adds_and_removes_slot_positions() -> None:
    cfg = alembic_config()
    command.downgrade(cfg, "0012")
    try:
        assert "slot_positions" not in columns("devices")
    finally:
        command.upgrade(cfg, "head")
    assert "slot_positions" in columns("devices")
