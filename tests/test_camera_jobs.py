"""The camera worker jobs: classify_snapshots (queue, retries) and drawer_fallback (the timeout)."""

from collections.abc import Callable, Iterator
from datetime import timedelta

import pytest
from sqlalchemy import select, text
from sqlalchemy.orm import Session

from app import jobs
from app import storage as app_storage
from app.config import settings
from app.database import engine
from app.jobs import JOBS, classify_snapshots_job, drawer_fallback_job
from app.models import CameraReading, DeviceSnapshot, DoseLog
from app.services import camera_service, event_service
from computer_vision import runtime
from tests.conftest import make_user
from tests.factories import make_device
from tests.test_camera_rules import (
    Bottle,
    Camera,
    baseline,
    events,
    fake_camera,
    fresh,
    make_bottle,
    notes,
    open_drawer,
    snapshot,
    utc,
)


@pytest.fixture
def factory(db: Session, monkeypatch: pytest.MonkeyPatch) -> Callable[[], Session]:
    """Hands the jobs the test session; close() is a no-op so the test keeps it."""
    monkeypatch.setattr(db, "close", lambda: None)
    return lambda: db


@pytest.fixture
def camera(monkeypatch: pytest.MonkeyPatch) -> Camera:
    return fake_camera(monkeypatch)


@pytest.fixture
def bottle(frozen_now, db: Session, user) -> Bottle:
    return make_bottle(db, user)


def queued(db: Session, camera: Camera, bottle: Bottle, slots: dict, at=utc(9, 59), **kw) -> DeviceSnapshot:
    photo = snapshot(db, bottle.device, at)
    camera.sees(photo.storage_key, slots, **kw)
    return photo


# ---------------------------------------------------------------- registry and lock


def test_registry_has_the_camera_jobs() -> None:
    by_id = {job.id: job for job in JOBS}
    assert by_id["classify_snapshots"].func is classify_snapshots_job
    assert by_id["classify_snapshots"].interval == timedelta(seconds=10)
    assert by_id["drawer_fallback"].func is drawer_fallback_job
    assert by_id["drawer_fallback"].interval == timedelta(seconds=60)
    assert not by_id["classify_snapshots"].run_at_start and not by_id["drawer_fallback"].run_at_start


@pytest.fixture
def camera_lock_elsewhere() -> Iterator[None]:
    """Another worker holds the shared camera lock."""
    other = engine.connect()
    other.execute(text("SELECT pg_advisory_lock(hashtext(:name))"), {"name": jobs.CAMERA_LOCK})
    try:
        yield
    finally:
        other.execute(text("SELECT pg_advisory_unlock(hashtext(:name))"), {"name": jobs.CAMERA_LOCK})
        other.close()


def test_camera_jobs_share_one_lock(factory, camera_lock_elsewhere) -> None:
    assert classify_snapshots_job(factory) is None
    assert drawer_fallback_job(factory) is None


# ---------------------------------------------------------------- classify_snapshots


def test_classify_job_reads_a_queued_photo(bottle, db, camera, factory):
    baseline(db, bottle.device, {1: 10})
    open_drawer(db, bottle.device)
    photo = queued(db, camera, bottle, {1: (9, 0.95)})

    assert classify_snapshots_job(factory) == 1
    snap = fresh(db, DeviceSnapshot, photo)
    assert (snap.status, snap.attempts, snap.last_error) == ("done", 1, None)
    assert snap.processed_at is not None
    assert fresh(db, DoseLog, bottle.due).verified_by == "camera"
    assert classify_snapshots_job(factory) == 0  # nothing queued any more


def test_photos_of_one_bottle_are_read_in_order(bottle, db, camera, factory):
    other = make_device(db, owner=make_user(db, email="other@example.com"), serial="MC-CAM-0002", slots=1)
    first = queued(db, camera, bottle, {1: (9, 0.95)}, at=utc(9, 59))
    second = queued(db, camera, bottle, {1: (8, 0.95)}, at=utc(9, 59, 30))
    elsewhere = snapshot(db, other, utc(9, 50))  # its owner gave no photo consent: failed, not read

    assert camera_service.classify_queued(db) == 2  # `second` waits for `first`
    db.expire_all()
    assert (db.get(DeviceSnapshot, first.id).status, db.get(DeviceSnapshot, second.id).status) == (
        "done",
        "queued",
    )
    assert db.get(DeviceSnapshot, elsewhere.id).status == "failed"
    assert camera_service.classify_queued(db) == 1
    assert fresh(db, DeviceSnapshot, second).status == "done"


def test_deleted_photos_are_never_picked_up(bottle, db, camera):
    photo = snapshot(db, bottle.device, utc(9, 59), status="deleted")
    assert camera_service.classify_queued(db) == 0
    assert fresh(db, DeviceSnapshot, photo).status == "deleted"


def test_photo_missing_from_storage_fails_at_once_and_the_drawer_rule_decides(
    bottle, db, camera, monkeypatch
):
    class Gone:
        def get(self, key):
            raise app_storage.ObjectNotFound(key)

    monkeypatch.setattr(app_storage, "get_storage", lambda: Gone())
    open_drawer(db, bottle.device)
    photo = queued(db, camera, bottle, {1: (9, 0.95)})
    assert camera_service.classify_queued(db) == 1
    snap = fresh(db, DeviceSnapshot, photo)
    assert (snap.status, snap.attempts, snap.last_error) == ("failed", 1, "photo missing from storage")
    assert fresh(db, DoseLog, bottle.due).verified_by == "device"
    assert [event.occurred_at for event in events(db, "camera_error")] == [utc(9, 58)]


def test_failing_photo_is_retried_then_failed_and_the_drawer_rule_decides(
    bottle, db, camera, factory, monkeypatch
):
    def broken(jpeg, hardware, counter):
        raise RuntimeError("model crashed")

    monkeypatch.setattr(camera_service, "read_photo", broken)
    open_drawer(db, bottle.device)
    photo = queued(db, camera, bottle, {})

    for attempt in (1, 2):
        assert classify_snapshots_job(factory) == 1
        snap = fresh(db, DeviceSnapshot, photo)
        assert (snap.status, snap.attempts, snap.last_error) == (
            "queued",
            attempt,
            "RuntimeError: model crashed",
        )
        assert fresh(db, DoseLog, bottle.due).status == "pending"

    assert classify_snapshots_job(factory) == 1
    snap = fresh(db, DeviceSnapshot, photo)
    assert (snap.status, snap.attempts, snap.last_error) == ("failed", 3, "RuntimeError: model crashed")
    [marker] = events(db, "camera_error")
    assert marker.occurred_at == utc(9, 58)
    dose = fresh(db, DoseLog, bottle.due)
    assert (dose.status, dose.verified_by) == ("taken", "device")
    assert classify_snapshots_job(factory) == 0


def test_a_failed_attempt_leaves_no_partial_rows(bottle, db, camera, monkeypatch):
    def explode(*args, **kwargs):
        raise ValueError("bad slot")

    baseline(db, bottle.device, {1: 10})
    photo = queued(db, camera, bottle, {1: (9, 0.95)})
    monkeypatch.setattr(camera_service, "_decide_slot", explode)
    camera_service.classify_queued(db)
    db.expire_all()
    assert db.scalars(select(CameraReading).where(CameraReading.snapshot_id == photo.id)).all() == []
    assert db.get(DeviceSnapshot, photo.id).status == "queued"


def test_giving_up_survives_a_broken_fallback(bottle, db, camera, monkeypatch):
    def broken(*args, **kwargs):
        raise RuntimeError("no photo")

    def fallback_fails(*args, **kwargs):
        raise RuntimeError("database hiccup")

    monkeypatch.setattr(camera_service, "read_photo", broken)
    monkeypatch.setattr(camera_service, "camera_error", fallback_fails)
    photo = snapshot(db, bottle.device, utc(9, 59), attempts=2)
    assert camera_service.classify_queued(db) == 1
    snap = fresh(db, DeviceSnapshot, photo)
    assert (snap.status, snap.attempts, snap.last_error) == ("failed", 3, "RuntimeError: no photo")


# ---------------------------------------------------------------- drawer_fallback


def test_no_camera_result_in_time_applies_the_drawer_rule(bottle, db, camera, factory):
    open_drawer(db, bottle.device, at=utc(9, 55))  # now 10:00, timeout 2 min

    assert drawer_fallback_job(factory) == 1
    dose = fresh(db, DoseLog, bottle.due)
    assert (dose.status, dose.verified_by, dose.needs_confirmation) == ("taken", "device", False)
    [marker] = events(db, "camera_error")
    assert marker.occurred_at == utc(9, 55)
    assert events(db, "drawer_opened")[0].matched_dose_id == dose.id
    assert drawer_fallback_job(factory) == 0  # once per opening

    # The photo arrives late: stored and counted, but it doesn't decide again.
    baseline(db, bottle.device, {1: 10}, at=utc(9))
    queued(db, camera, bottle, {1: (9, 0.95)}, at=utc(9, 56))
    camera_service.classify_queued(db)
    assert fresh(db, DoseLog, bottle.due).verified_by == "device"
    assert events(db, "pill_removed")[0].matched_dose_id is None


def test_fallback_waits_for_the_timeout(bottle, db, camera):
    open_drawer(db, bottle.device, at=utc(9, 59))
    assert camera_service.apply_drawer_fallback(db) == 0
    assert camera_service.apply_drawer_fallback(db, now=utc(10, 1)) == 1


def test_fallback_skips_openings_the_camera_decided(bottle, db, camera):
    baseline(db, bottle.device, {1: 10})
    open_drawer(db, bottle.device, at=utc(9, 55))
    queued(db, camera, bottle, {1: (10, 0.95)}, at=utc(9, 56))  # nothing taken
    camera_service.classify_queued(db)
    assert camera_service.apply_drawer_fallback(db) == 0
    assert fresh(db, DoseLog, bottle.due).status == "pending"  # rule 3 stands
    assert events(db, "camera_error") == []


def test_fallback_with_two_doses_due_asks_about_each(frozen_now, db, user, camera):
    bottle = make_bottle(db, user, concor_at="09:50")
    open_drawer(db, bottle.device, at=utc(9, 55))
    assert camera_service.apply_drawer_fallback(db) == 1
    for dose in (bottle.due, bottle.later):
        dose = fresh(db, DoseLog, dose)
        assert (dose.verified_by, dose.needs_confirmation) == ("device", True)
        assert f"dose_unconfirmed:{dose.id}" in notes(db)


def test_fallback_ignores_old_openings_and_other_modes(bottle, db, camera, monkeypatch):
    event_service.record_event(db, bottle.device.id, "drawer_opened", utc(9) - timedelta(days=8))
    assert camera_service.apply_drawer_fallback(db) == 0
    open_drawer(db, bottle.device, at=utc(9, 55))
    for mode in ("off", "shadow"):
        monkeypatch.setattr(settings, "camera_mode", mode)
        assert camera_service.apply_drawer_fallback(db) == 0


# ---------------------------------------------------------------- the vision runtime wrappers


def test_vision_runtime_is_called_lazily_and_the_counter_cached(monkeypatch):
    loaded = []
    monkeypatch.setitem(runtime.__dict__, "get_counter", lambda name, path: loaded.append(name) or "counter")
    monkeypatch.setitem(
        runtime.__dict__, "read_photo", lambda jpeg, hardware, counter: (jpeg, hardware, counter)
    )
    monkeypatch.setattr(camera_service, "_counters", {})
    monkeypatch.setattr(settings, "vision_counter", "opencv")

    assert camera_service._counter() == "counter"
    assert camera_service._counter() == "counter"
    assert loaded == ["opencv"]
    assert camera_service.read_photo(b"jpg", "drawer-v1", "counter") == (b"jpg", "drawer-v1", "counter")
