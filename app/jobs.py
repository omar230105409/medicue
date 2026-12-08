"""Background jobs (plan decision D2).

Each job runs through `run_locked`, which opens its own session (never `get_db`), takes a
transaction-scoped PostgreSQL advisory lock named after the job and skips the run if another
worker holds it. The lock is released automatically at commit/rollback, so a crashed worker
can never leave it behind. Jobs are idempotent, so a skipped or repeated run is harmless.

`JOBS` is the single source of truth for what runs and how often; `app.worker` schedules it.
"""

import logging
import time
import uuid
from collections.abc import Callable
from dataclasses import dataclass
from datetime import timedelta

from sqlalchemy import text
from sqlalchemy.orm import Session

from app.database import SessionLocal
from app.models import DoseLog
from app.services import (
    camera_service,
    dose_generation,
    notification_service,
    push_sender,
    push_service,
    snapshot_service,
    sync_service,
)

logger = logging.getLogger(__name__)

GENERATE_DOSES = "generate_pending_doses"
MARK_MISSED = "mark_missed_doses"
NOTIFY_DEVICES_OFFLINE = "notify_devices_offline"
CLASSIFY_SNAPSHOTS = "classify_snapshots"
DRAWER_FALLBACK = "drawer_fallback"
PURGE_SNAPSHOTS = "purge_snapshots"
PUSH_NOTIFICATIONS = "push_notifications"
PURGE_SYNC_DELETIONS = "purge_sync_deletions"
# Both camera jobs decide doses of drawer openings, so they share one lock and never run at once
# (otherwise a photo being read and the timeout could both decide the same opening).
CAMERA_LOCK = "camera_decisions"

SessionFactory = Callable[[], Session]


def run_locked[T](
    job_name: str,
    fn: Callable[[Session], T],
    session_factory: SessionFactory = SessionLocal,
    lock_name: str | None = None,
    *,
    wait: bool = False,
) -> T | None:
    """Run `fn(db)` in one transaction while holding the advisory lock `lock_name` (default: `job_name`),
    then commit. With `wait`, wait for the lock instead of skipping the run.

    Returns fn's result, or None when the lock is held elsewhere or fn raised. Never raises
    (except for a failure while closing the session): a failing job must not kill the scheduler.
    """
    started = time.monotonic()
    db = session_factory()
    try:
        params = {"name": lock_name or job_name}
        if wait:
            db.execute(text("SELECT pg_advisory_xact_lock(hashtext(:name))"), params)
            acquired = True
        else:
            acquired = db.execute(
                text("SELECT pg_try_advisory_xact_lock(hashtext(:name))"), params
            ).scalar_one()
        if not acquired:
            db.rollback()
            logger.info("job %s skipped, another worker holds the lock", job_name)
            return None
        result = fn(db)
        db.commit()
    except Exception:
        db.rollback()
        logger.exception("job %s failed after %.3f s; rolled back", job_name, time.monotonic() - started)
        return None
    finally:
        db.close()
    logger.info("job %s finished in %.3f s: %r", job_name, time.monotonic() - started, result)
    return result


# ---------------------------------------------------------------- generate_pending_doses


def _generate(db: Session) -> int:
    return dose_generation.generate_pending_doses(db)


def generate_doses_job(session_factory: SessionFactory = SessionLocal) -> int | None:
    """Pending doses for today and tomorrow in each patient's timezone. Returns rows inserted."""
    return run_locked(GENERATE_DOSES, _generate, session_factory)


# ---------------------------------------------------------------- mark_missed_doses


def _after_missed(db: Session, doses: list[DoseLog]) -> None:
    """Hook for doses that just became missed; runs inside the job's transaction.

    Sends the `dose_missed` / `caregiver_missed` notifications (plan 6.6), so they commit
    atomically with the status change and are written in exactly one place.
    """
    notification_service.notify_dose_missed(db, doses)


def _mark_missed(db: Session) -> int:
    # Imported lazily: dose_service lands separately and this module must import without it.
    from app.services import dose_service

    doses = dose_service.mark_missed_doses(db)
    _after_missed(db, doses)
    return len(doses)


def mark_missed_job(session_factory: SessionFactory = SessionLocal) -> int | None:
    """`pending` doses past their window_end -> `missed`. Returns how many changed."""
    return run_locked(MARK_MISSED, _mark_missed, session_factory)


# ---------------------------------------------------------------- notify_devices_offline


def _notify_offline(db: Session) -> int:
    return notification_service.notify_devices_offline(db)


def notify_devices_offline_job(session_factory: SessionFactory = SessionLocal) -> int | None:
    """`device_offline` for bottles unseen for 30+ min (once per owner-local day). Returns rows inserted."""
    return run_locked(NOTIFY_DEVICES_OFFLINE, _notify_offline, session_factory)


# ---------------------------------------------------------------- camera (docs/CAMERA_VISION_PLAN.md)


def _claim(db: Session) -> list[uuid.UUID]:
    return camera_service.claim_queued(db)


def classify_snapshots_job(session_factory: SessionFactory = SessionLocal) -> int | None:
    """Read a small batch of queued drawer photos and apply the camera rules. Returns photos handled.

    Two transactions: the claim (stuck photos reclaimed, the batch marked processing, attempts + 1) is
    committed before any photo is read, so a worker killed mid-photo still used up an attempt and
    camera_service.reclaim_stuck picks the photo up later. Both hold the camera lock; the read waits for it
    so a claimed batch is not left waiting for the reclaim.
    """
    claimed = run_locked(CLASSIFY_SNAPSHOTS, _claim, session_factory, lock_name=CAMERA_LOCK)
    if not claimed:
        return None if claimed is None else 0
    return run_locked(
        CLASSIFY_SNAPSHOTS,
        lambda db: camera_service.process_claimed(db, claimed),
        session_factory,
        lock_name=CAMERA_LOCK,
        wait=True,
    )


def _drawer_fallback(db: Session) -> int:
    return camera_service.apply_drawer_fallback(db)


def drawer_fallback_job(session_factory: SessionFactory = SessionLocal) -> int | None:
    """CAMERA_MODE=on: drawer openings with no camera result in time -> the drawer rule. Returns how many."""
    return run_locked(DRAWER_FALLBACK, _drawer_fallback, session_factory, lock_name=CAMERA_LOCK)


def _purge_snapshots(db: Session) -> int:
    return snapshot_service.purge_old_snapshots(db)


def purge_snapshots_job(session_factory: SessionFactory = SessionLocal) -> int | None:
    """Law 151/2020 retention: delete bottle photos older than SNAPSHOT_RETENTION_DAYS (readings stay).
    Returns photos deleted."""
    return run_locked(PURGE_SNAPSHOTS, _purge_snapshots, session_factory)


def _purge_sync_deletions(db: Session) -> int:
    return sync_service.purge_old_deletions(db)


def purge_sync_deletions_job(session_factory: SessionFactory = SessionLocal) -> int | None:
    """Forget deleted-dose records older than an app can sync from (30 days). Returns rows removed."""
    return run_locked(PURGE_SYNC_DELETIONS, _purge_sync_deletions, session_factory)


# ---------------------------------------------------------------- push_notifications (docs/PUSH.md)


def _push(db: Session) -> dict[str, int]:
    try:
        sender = push_sender.get_sender()
    except push_sender.PushConfigError:
        logger.exception("push stopped: fix the Firebase settings (docs/PUSH.md)")
        return {"config_error": 1}
    counts = push_service.dispatch_pending(db, sender)
    if removed := push_service.purge_stale_tokens(db):
        counts["stale_phones_removed"] = removed
    return counts


def push_notifications_job(session_factory: SessionFactory = SessionLocal) -> dict[str, int] | None:
    """Send new feed notifications to the users' phones and stamp them pushed. Returns counts."""
    return run_locked(PUSH_NOTIFICATIONS, _push, session_factory)


# ---------------------------------------------------------------- registry


@dataclass(frozen=True)
class JobSpec:
    """One scheduled job: an interval trigger, optionally also fired once when the worker starts."""

    id: str
    func: Callable[[], object]
    interval: timedelta
    run_at_start: bool = False


JOBS: tuple[JobSpec, ...] = (
    JobSpec(GENERATE_DOSES, generate_doses_job, timedelta(minutes=60), run_at_start=True),
    JobSpec(MARK_MISSED, mark_missed_job, timedelta(seconds=60)),
    JobSpec(NOTIFY_DEVICES_OFFLINE, notify_devices_offline_job, timedelta(minutes=10)),
    JobSpec(CLASSIFY_SNAPSHOTS, classify_snapshots_job, timedelta(seconds=10)),
    JobSpec(DRAWER_FALLBACK, drawer_fallback_job, timedelta(seconds=60)),
    JobSpec(PURGE_SNAPSHOTS, purge_snapshots_job, timedelta(hours=1), run_at_start=True),
    JobSpec(PUSH_NOTIFICATIONS, push_notifications_job, timedelta(seconds=5)),
    JobSpec(PURGE_SYNC_DELETIONS, purge_sync_deletions_job, timedelta(hours=1)),
)
