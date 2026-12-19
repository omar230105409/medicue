"""Background jobs (app/jobs.py) and the worker process wiring (app/worker.py)."""

import importlib.util
import logging
import signal
import sys
import threading
import time
import types
from collections.abc import Callable
from datetime import UTC, datetime, timedelta

import pytest
from apscheduler.triggers.interval import IntervalTrigger
from sqlalchemy import func, select, text
from sqlalchemy.orm import Session

import app.services
from app import jobs, worker
from app.database import SessionLocal, engine
from app.jobs import (
    JOBS,
    JobSpec,
    generate_doses_job,
    mark_missed_job,
    notify_devices_offline_job,
    run_locked,
)
from app.models import Caregiver, DoseLog, MedicineCatalog, Notification, Schedule, User
from tests.conftest import make_user
from tests.factories import make_device, make_dose_log, make_medicine, make_schedule, put_in_slot

HAS_DOSE_SERVICE = importlib.util.find_spec("app.services.dose_service") is not None


@pytest.fixture
def factory(db: Session, monkeypatch: pytest.MonkeyPatch) -> Callable[[], Session]:
    """A session factory handing out the test `db` session; close() is a no-op so the fixture keeps it.

    The test session turns commits into savepoints, so the job's commit is safe and rolled back later.
    """
    monkeypatch.setattr(db, "close", lambda: None)
    return lambda: db


def holds_advisory_lock(db: Session, name: str) -> bool:
    return db.execute(
        text(
            "SELECT EXISTS (SELECT 1 FROM pg_locks WHERE locktype = 'advisory' AND pid = pg_backend_pid() "
            "AND objid = (hashtext(:name)::bigint & 4294967295)::oid)"
        ),
        {"name": name},
    ).scalar_one()


def new_schedule(db: Session, owner: User, **schedule_kwargs) -> Schedule:
    device = make_device(db, owner=owner, serial="MC-JOBS-0001", slots=1)
    medicine = make_medicine(db, owner, name="Jobs Med")
    slot = put_in_slot(db, device.slots[0], medicine)
    return make_schedule(db, medicine, slot, **schedule_kwargs)


def dose_count(db: Session, schedule: Schedule) -> int:
    return db.scalar(select(func.count()).select_from(DoseLog).where(DoseLog.schedule_id == schedule.id))


def fake_dose_service(monkeypatch: pytest.MonkeyPatch, mark: Callable[..., list]) -> None:
    """Point `from app.services import dose_service` at a stub, whether or not the real module exists."""
    stub = types.ModuleType("app.services.dose_service")
    stub.mark_missed_doses = mark
    monkeypatch.setitem(sys.modules, "app.services.dose_service", stub)
    monkeypatch.setattr(app.services, "dose_service", stub, raising=False)


# ---------------------------------------------------------------- run_locked


def test_run_locked_holds_lock_commits_and_returns(db: Session, factory, monkeypatch, caplog) -> None:
    commits: list[bool] = []
    real_commit = db.commit
    monkeypatch.setattr(db, "commit", lambda: (commits.append(True), real_commit())[1])
    caplog.set_level(logging.INFO, logger="app.jobs")

    def fn(session: Session) -> str:
        assert session is db
        assert holds_advisory_lock(session, "test-job")
        return "done"

    assert run_locked("test-job", fn, factory) == "done"
    assert commits == [True]
    assert "job test-job finished in" in caplog.text
    assert "'done'" in caplog.text


def test_run_locked_releases_lock_and_closes_with_real_sessions(monkeypatch) -> None:
    closed: list[Session] = []

    def tracking_factory() -> Session:
        session = SessionLocal()
        real_close = session.close
        monkeypatch.setattr(session, "close", lambda: (closed.append(session), real_close())[1])
        return session

    assert (
        run_locked(
            "test-real-session", lambda s: s.execute(text("SELECT 41 + 1")).scalar_one(), tracking_factory
        )
        == 42
    )
    assert len(closed) == 1
    # The xact lock ended with the commit: another connection can take it at once.
    with engine.connect() as other:
        assert other.execute(text("SELECT pg_try_advisory_lock(hashtext('test-real-session'))")).scalar_one()
        other.execute(text("SELECT pg_advisory_unlock(hashtext('test-real-session'))"))


def test_run_locked_skips_when_lock_held_elsewhere(factory, caplog) -> None:
    caplog.set_level(logging.INFO, logger="app.jobs")
    called: list[bool] = []
    with engine.connect() as other:
        other.execute(text("SELECT pg_advisory_lock(hashtext('test-busy-job'))"))
        try:
            assert run_locked("test-busy-job", lambda s: called.append(True), factory) is None
        finally:
            other.execute(text("SELECT pg_advisory_unlock(hashtext('test-busy-job'))"))
    assert called == []
    assert "job test-busy-job skipped, another worker holds the lock" in caplog.text


def test_run_locked_rolls_back_and_swallows_errors(db: Session, factory, caplog) -> None:
    owner = make_user(db)
    schedule = new_schedule(db, owner)

    def fn(session: Session) -> None:
        session.add(DoseLog(schedule_id=schedule.id, scheduled_at=datetime(2026, 11, 27, 6, 0, tzinfo=UTC)))
        session.flush()
        raise RuntimeError("boom")

    assert run_locked("test-failing-job", fn, factory) is None  # did not raise
    record = next(r for r in caplog.records if r.levelno == logging.ERROR)
    assert "job test-failing-job failed after" in record.getMessage()
    assert record.exc_info is not None and isinstance(record.exc_info[1], RuntimeError)
    assert dose_count(db, schedule) == 0  # the flushed insert was rolled back


def test_run_locked_rolls_back_with_real_sessions() -> None:
    name = "job-rollback-probe-catalog-item"

    def fn(session: Session) -> None:
        session.add(MedicineCatalog(name=name))
        session.flush()
        raise ValueError("nope")

    assert run_locked("test-rollback", fn, SessionLocal) is None
    with SessionLocal() as session:
        assert session.scalar(select(func.count()).where(MedicineCatalog.name == name)) == 0


# ---------------------------------------------------------------- generate_pending_doses


def test_generate_doses_job_inserts_and_is_idempotent(frozen_now, db: Session, factory) -> None:
    owner = make_user(db, timezone="Africa/Cairo")
    schedule = new_schedule(db, owner, times=["08:00", "20:00"])
    # Frozen at 12:00 Cairo: today 20:00, tomorrow 08:00 and 20:00.
    assert generate_doses_job(factory) == 3
    assert dose_count(db, schedule) == 3
    assert generate_doses_job(factory) == 0


def test_generate_doses_job_calls_service_with_session(monkeypatch, factory, db: Session) -> None:
    seen: list[Session] = []
    monkeypatch.setattr(jobs.dose_generation, "generate_pending_doses", lambda s: (seen.append(s), 7)[1])
    assert generate_doses_job(factory) == 7
    assert seen == [db]


# ---------------------------------------------------------------- mark_missed_doses


def test_mark_missed_job_calls_service_and_hook(monkeypatch, factory, db: Session) -> None:
    missed = [object(), object()]
    fake_dose_service(monkeypatch, lambda session: missed if session is db else [])
    hooked: list[tuple[Session, list]] = []
    monkeypatch.setattr(jobs, "_after_missed", lambda session, doses: hooked.append((session, doses)))
    assert mark_missed_job(factory) == 2
    assert hooked == [(db, missed)]


def test_mark_missed_job_with_nothing_missed(monkeypatch, factory) -> None:
    fake_dose_service(monkeypatch, lambda session: [])
    assert mark_missed_job(factory) == 0


def test_mark_missed_job_failure_is_contained(monkeypatch, factory, caplog) -> None:
    def broken(session: Session) -> list:
        raise RuntimeError("db hiccup")

    fake_dose_service(monkeypatch, broken)
    assert mark_missed_job(factory) is None
    assert "job mark_missed_doses failed" in caplog.text


def test_after_missed_hook_sends_missed_notifications(monkeypatch, db: Session) -> None:
    seen: list[tuple[Session, list]] = []
    monkeypatch.setattr(
        jobs.notification_service, "notify_dose_missed", lambda session, doses: seen.append((session, doses))
    )
    doses = [object()]
    assert jobs._after_missed(db, doses) is None
    assert seen == [(db, doses)]


def notifications_of(db: Session, user: User) -> list[Notification]:
    return list(db.scalars(select(Notification).where(Notification.user_id == user.id)))


@pytest.mark.skipif(not HAS_DOSE_SERVICE, reason="app/services/dose_service.py has not landed yet")
def test_mark_missed_job_end_to_end(frozen_now, db: Session, factory) -> None:
    owner = make_user(db, timezone="Africa/Cairo")
    schedule = new_schedule(db, owner, times=["08:00"])
    past = make_dose_log(db, schedule, frozen_now - timedelta(hours=4))  # window (<= 60 min) long closed
    future = make_dose_log(db, schedule, frozen_now + timedelta(hours=20))
    assert mark_missed_job(factory) == 1
    db.refresh(past)
    db.refresh(future)
    assert past.status == "missed"
    assert future.status == "pending"
    assert mark_missed_job(factory) == 0  # idempotent


@pytest.mark.skipif(not HAS_DOSE_SERVICE, reason="app/services/dose_service.py has not landed yet")
def test_mark_missed_job_notifies_patient_and_caregiver_once(frozen_now, db: Session, factory) -> None:
    owner = make_user(db, timezone="Africa/Cairo")
    caregiver = make_user(db, email="carer@example.com", role=2)
    db.add(Caregiver(patient_id=owner.id, caregiver_id=caregiver.id))
    db.commit()
    schedule = new_schedule(db, owner, times=["08:00"])
    dose = make_dose_log(db, schedule, frozen_now - timedelta(hours=4))

    assert mark_missed_job(factory) == 1
    [mine] = notifications_of(db, owner)
    [theirs] = notifications_of(db, caregiver)
    assert (mine.id, mine.type, mine.patient_id) == (f"dose_missed:{dose.id}", "dose_missed", None)
    assert (theirs.id, theirs.type, theirs.patient_id) == (
        f"caregiver_missed:{dose.id}:{caregiver.id}",
        "caregiver_missed",
        owner.id,
    )
    for note in (mine, theirs):
        assert (note.medicine_name, note.slot_number, note.scheduled_at) == ("Jobs Med", 1, dose.scheduled_at)

    assert mark_missed_job(factory) == 0
    assert db.scalar(select(func.count()).select_from(Notification)) == 2


# ---------------------------------------------------------------- notify_devices_offline


def test_notify_devices_offline_job_end_to_end(frozen_now, db: Session, factory) -> None:
    owner = make_user(db, timezone="Africa/Cairo")
    device = make_device(db, owner=owner, serial="MC-JOBS-OFF1", slots=1)
    device.last_seen_at = frozen_now - timedelta(minutes=31)
    db.commit()
    assert notify_devices_offline_job(factory) == 1
    [note] = notifications_of(db, owner)
    assert (note.id, note.type) == (f"device_offline:{device.id}:2026-11-26", "device_offline")
    assert notify_devices_offline_job(factory) == 0  # once per local day


def test_notify_devices_offline_job_calls_service_with_session(monkeypatch, factory, db: Session) -> None:
    seen: list[Session] = []
    monkeypatch.setattr(jobs.notification_service, "notify_devices_offline", lambda s: (seen.append(s), 3)[1])
    assert notify_devices_offline_job(factory) == 3
    assert seen == [db]


def test_purge_snapshots_job_calls_the_retention_service(monkeypatch, factory, db: Session) -> None:
    seen: list[Session] = []
    monkeypatch.setattr(jobs.snapshot_service, "purge_old_snapshots", lambda s: (seen.append(s), 2)[1])
    assert jobs.purge_snapshots_job(factory) == 2
    assert seen == [db]
    assert any(spec.id == jobs.PURGE_SNAPSHOTS and spec.run_at_start for spec in jobs.JOBS)


# ---------------------------------------------------------------- registry + worker


def test_registry() -> None:
    by_id = {job.id: job for job in JOBS}
    assert len(JOBS) == len(by_id)  # ids are unique
    assert {"generate_pending_doses", "mark_missed_doses", "notify_devices_offline"} <= set(by_id)
    assert by_id["generate_pending_doses"].func is generate_doses_job
    assert by_id["generate_pending_doses"].interval == timedelta(minutes=60)
    assert by_id["generate_pending_doses"].run_at_start is True
    assert by_id["mark_missed_doses"].func is mark_missed_job
    assert by_id["mark_missed_doses"].interval == timedelta(seconds=60)
    assert by_id["mark_missed_doses"].run_at_start is False
    assert by_id["notify_devices_offline"].func is notify_devices_offline_job
    assert by_id["notify_devices_offline"].interval == timedelta(minutes=10)
    assert by_id["notify_devices_offline"].run_at_start is False


def test_build_scheduler_registers_jobs() -> None:
    start = datetime(2026, 11, 26, 10, 0, tzinfo=UTC)
    scheduler = worker.build_scheduler(now=start)
    assert not scheduler.running
    assert str(scheduler.timezone) == "UTC"
    jobs_by_id = {job.id: job for job in scheduler.get_jobs()}
    assert set(jobs_by_id) == {job.id for job in JOBS}

    generate, missed = jobs_by_id["generate_pending_doses"], jobs_by_id["mark_missed_doses"]
    offline = jobs_by_id["notify_devices_offline"]
    assert generate.func is generate_doses_job
    assert missed.func is mark_missed_job
    assert offline.func is notify_devices_offline_job
    for job, seconds in ((generate, 3600), (missed, 60), (offline, 600)):
        assert isinstance(job.trigger, IntervalTrigger)
        assert job.trigger.interval == timedelta(seconds=seconds)
        assert str(job.trigger.timezone) == "UTC"
    # Not-yet-started jobs receive the scheduler's job defaults when it starts (checked in the test below).
    assert scheduler._job_defaults == {"coalesce": True, "max_instances": 1, "misfire_grace_time": 30}
    assert generate.next_run_time == start  # also runs once right away
    assert not hasattr(missed, "next_run_time")  # computed at start: one interval later
    assert not hasattr(offline, "next_run_time")


def test_build_scheduler_defaults_to_now() -> None:
    before = datetime.now(UTC)
    scheduler = worker.build_scheduler()
    generate = scheduler.get_job("generate_pending_doses")
    assert before <= generate.next_run_time <= datetime.now(UTC)


def test_shutdown_handler(caplog) -> None:
    caplog.set_level(logging.INFO, logger="app.worker")

    class FakeScheduler:
        def __init__(self) -> None:
            self.running = True
            self.calls: list[bool] = []

        def shutdown(self, wait: bool) -> None:
            self.calls.append(wait)
            self.running = False

    scheduler = FakeScheduler()
    handler = worker.make_shutdown_handler(scheduler)
    handler(signal.SIGTERM, None)
    handler(signal.SIGINT, None)  # second signal: already stopped, nothing to do
    assert scheduler.calls == [True]
    assert "received SIGTERM, shutting down" in caplog.text
    assert "received SIGINT" in caplog.text


def test_shutdown_handler_unblocks_a_running_scheduler() -> None:
    scheduler = worker.build_scheduler(jobs=(JobSpec("noop", lambda: None, timedelta(hours=1)),))
    thread = threading.Thread(target=scheduler.start, daemon=True)
    thread.start()
    deadline = time.monotonic() + 5
    while not scheduler.running and time.monotonic() < deadline:
        time.sleep(0.01)
    assert scheduler.running
    job = scheduler.get_job("noop")
    assert (job.coalesce, job.max_instances, job.misfire_grace_time) == (True, 1, 30)
    assert job.next_run_time > datetime.now(UTC) + timedelta(minutes=59)  # not run_at_start

    worker.make_shutdown_handler(scheduler)(signal.SIGTERM, None)

    thread.join(timeout=5)
    assert not thread.is_alive()  # start() returned
    assert not scheduler.running


def test_main_wires_logging_signals_and_scheduler(monkeypatch, caplog) -> None:
    caplog.set_level(logging.INFO, logger="app.worker")
    installed: dict[int, Callable] = {}
    monkeypatch.setattr(worker.signal, "signal", lambda sig, handler: installed.__setitem__(sig, handler))
    logging_calls: list[dict] = []
    monkeypatch.setattr(worker.logging, "basicConfig", lambda **kwargs: logging_calls.append(kwargs))
    started: list[object] = []

    def fake_start(self) -> None:
        started.append(self)
        assert {job.id for job in self.get_jobs()} == {job.id for job in JOBS}

    monkeypatch.setattr(worker.BlockingScheduler, "start", fake_start)

    worker.main()

    assert len(started) == 1
    assert set(installed) == {signal.SIGINT, signal.SIGTERM}
    assert installed[signal.SIGINT] is installed[signal.SIGTERM]
    assert logging_calls == [{"level": logging.INFO, "format": worker.LOG_FORMAT}]
    assert (
        "worker starting: generate_pending_doses every 1:00:00, mark_missed_doses every 0:01:00, "
        "notify_devices_offline every 0:10:00" in caplog.text
    )
    assert "worker stopped" in caplog.text
