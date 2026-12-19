"""Offline sync (plan T2-5): what changed for a patient since the app last synced.

The app keeps a local copy of its medicines, schedules and doses. It calls GET /sync?since=<next_since
from its previous sync> and applies the answer: upsert every returned row (archived medicines and
inactive schedules included, so it can hide them) and delete the doses in deleted_dose_ids.

`updated_at` is set by a database trigger (migration 0010) when a row really changes; deleted doses are
recorded in sync_deletions by another trigger. A transaction that started before the sync but commits
after it can carry a slightly older updated_at, so next_since steps back SYNC_OVERLAP; the app may get a
row twice, never miss one (upserts are idempotent).
"""

from datetime import datetime, timedelta

from sqlalchemy import delete, func, select
from sqlalchemy.orm import Session, contains_eager

from app.exceptions import BadRequest
from app.models import DoseLog, Medicine, Schedule, SyncDeletion, User

SYNC_MAX_AGE = timedelta(days=30)  # older `since` -> reload everything; deletions are kept this long
SYNC_OVERLAP = timedelta(minutes=2)
CLOCK_SKEW = timedelta(minutes=5)


def database_now(db: Session) -> datetime:
    """The database's clock: updated_at comes from it, so `since` is compared on the same clock."""
    return db.scalar(select(func.clock_timestamp()))


def changes_since(db: Session, user: User, since: datetime) -> dict:
    now = database_now(db)
    if since > now + CLOCK_SKEW:
        raise BadRequest(
            "`since` is in the future. Use next_since from the last sync.", code="SYNC_SINCE_IN_FUTURE"
        )
    if since < now - SYNC_MAX_AGE:
        raise BadRequest(
            "The last sync is more than 30 days old: reload medicines, schedules and doses in full.",
            code="SYNC_TOO_OLD",
        )
    db.flush()
    medicines = db.scalars(
        select(Medicine)
        .where(Medicine.user_id == user.id, Medicine.updated_at > since)
        .order_by(Medicine.updated_at, Medicine.id)
    ).all()
    schedules = db.scalars(
        select(Schedule)
        .join(Schedule.medicine)
        .where(Medicine.user_id == user.id, Schedule.updated_at > since)
        .order_by(Schedule.updated_at, Schedule.id)
    ).all()
    doses = db.scalars(
        select(DoseLog)
        .join(DoseLog.schedule)
        .join(Schedule.medicine)
        .join(Schedule.slot)
        .options(
            contains_eager(DoseLog.schedule).contains_eager(Schedule.medicine),
            contains_eager(DoseLog.schedule).contains_eager(Schedule.slot),
        )
        .where(Medicine.user_id == user.id, DoseLog.updated_at > since)
        .order_by(DoseLog.scheduled_at, DoseLog.id)
    ).all()
    deleted = db.scalars(
        select(SyncDeletion.entity_id)
        .where(SyncDeletion.user_id == user.id, SyncDeletion.deleted_at > since)
        .order_by(SyncDeletion.id)
    ).all()
    return {
        "server_time": now,
        "next_since": now - SYNC_OVERLAP,
        "medicines": list(medicines),
        "schedules": list(schedules),
        "doses": list(doses),
        "deleted_dose_ids": list(dict.fromkeys(deleted)),
    }


def purge_old_deletions(db: Session) -> int:
    """Forget deletions no sync can ask for any more (older than SYNC_MAX_AGE). Returns rows removed."""
    cutoff = database_now(db) - SYNC_MAX_AGE - SYNC_OVERLAP
    return db.execute(delete(SyncDeletion).where(SyncDeletion.deleted_at < cutoff)).rowcount
