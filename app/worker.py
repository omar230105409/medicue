"""Background worker process: `python -m app.worker` (plan decision D2).

Runs the jobs in `app.jobs.JOBS` on an in-memory APScheduler 3.x scheduler. Run exactly one
worker per database in normal operation; if two run by mistake, the advisory locks taken by
`app.jobs.run_locked` make the second one skip each run instead of doing duplicate work.
"""

import logging
import signal
from collections.abc import Callable
from datetime import UTC, datetime
from types import FrameType

from apscheduler.schedulers.blocking import BlockingScheduler
from apscheduler.triggers.interval import IntervalTrigger
from apscheduler.util import undefined

from app.jobs import JOBS, JobSpec

logger = logging.getLogger("app.worker")

JOB_DEFAULTS = {
    "coalesce": True,  # after a pause, run a missed job once, not once per missed interval
    "max_instances": 1,  # never overlap a job with itself
    "misfire_grace_time": 30,  # seconds a run may start late before it is skipped
}
LOG_FORMAT = "%(asctime)s %(levelname)s [%(name)s] %(message)s"


def build_scheduler(jobs: tuple[JobSpec, ...] = JOBS, now: datetime | None = None) -> BlockingScheduler:
    """A scheduler with every job registered but not started; jobs with run_at_start fire at `now`."""
    start = now or datetime.now(UTC)
    scheduler = BlockingScheduler(timezone="UTC", job_defaults=JOB_DEFAULTS)
    for job in jobs:
        scheduler.add_job(
            job.func,
            IntervalTrigger(seconds=int(job.interval.total_seconds()), timezone="UTC"),
            id=job.id,
            name=job.id,
            next_run_time=start if job.run_at_start else undefined,
        )
    return scheduler


def configure_logging() -> None:
    logging.basicConfig(level=logging.INFO, format=LOG_FORMAT)


def make_shutdown_handler(scheduler: BlockingScheduler) -> Callable[[int, FrameType | None], None]:
    """Signal handler: stop the scheduler, letting a running job finish (its transaction commits)."""

    def handle(signum: int, frame: FrameType | None) -> None:
        logger.info("received %s, shutting down", signal.Signals(signum).name)
        if scheduler.running:
            scheduler.shutdown(wait=True)

    return handle


def main() -> None:
    configure_logging()
    scheduler = build_scheduler()
    handler = make_shutdown_handler(scheduler)
    for sig in (signal.SIGINT, signal.SIGTERM):
        signal.signal(sig, handler)
    logger.info("worker starting: %s", ", ".join(f"{job.id} every {job.interval}" for job in JOBS))
    scheduler.start()  # blocks until the shutdown handler stops it
    logger.info("worker stopped")


if __name__ == "__main__":
    main()
