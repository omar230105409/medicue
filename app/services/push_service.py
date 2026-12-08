"""Phone push notifications (plan T2-1, docs/PUSH.md).

The in-app feed (`notifications` table) stays the single source of truth: every writer keeps calling
`notification_service.create_notification`. The `push_notifications` job then sends each new row to the
phones of its user and stamps `pushed_at`, so

* a push is never sent twice (the row is stamped in the same transaction that sent it),
* an alert written by the API, a job or the camera all reach the phone the same way,
* a notification already read in the app (e.g. "Did you take it?" answered) is not pushed,
* old rows (worker down for hours) are stamped without a push: they stay in the feed only.

Services never commit; routers and jobs do.
"""

import logging
import uuid
from collections import Counter, defaultdict
from datetime import datetime, timedelta

from sqlalchemy import delete, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from app.config import settings
from app.core import timeutil
from app.models import Notification, PushToken, User
from app.services import notification_service
from app.services.push_sender import Outcome, PushConfigError, PushMessage, PushSender

logger = logging.getLogger(__name__)

MAX_PHONES_PER_USER = 10  # the oldest phones are dropped beyond this

TITLES = {
    "dose_due": "Time for your medicine",
    "dose_missed": "Missed dose",
    "caregiver_missed": "Missed dose",
    "low_supply": "Running low",
    "device_offline": "Bottle offline",
    "dose_unconfirmed": "Did you take it?",
    "wrong_slot": "Check your medicine",
    "strip_unreadable": "Check the strip",
    "possible_double_dose": "Possible double dose",
}


# ---------------------------------------------------------------- phones


def register_token(
    db: Session, user_id: uuid.UUID, token: str, platform: str, now: datetime | None = None
) -> None:
    """Remember this phone for the user. Registering again refreshes it; a token registered by another
    account (someone else logged in on this phone before) moves to this user."""
    now = timeutil.utcnow() if now is None else now
    statement = insert(PushToken).values(
        user_id=user_id, token=token, platform=platform, created_at=now, last_seen_at=now
    )
    db.execute(
        statement.on_conflict_do_update(
            constraint="push_tokens_token_key",
            set_={"user_id": user_id, "platform": platform, "last_seen_at": now},
        )
    )
    keep = (
        select(PushToken.id)
        .where(PushToken.user_id == user_id)
        .order_by(PushToken.last_seen_at.desc(), PushToken.id)
        .limit(MAX_PHONES_PER_USER)
    )
    db.execute(delete(PushToken).where(PushToken.user_id == user_id, PushToken.id.not_in(keep)))


def unregister_token(db: Session, user_id: uuid.UUID, token: str) -> bool:
    """Forget the phone (logout). True if it was registered to this user."""
    result = db.execute(delete(PushToken).where(PushToken.user_id == user_id, PushToken.token == token))
    return result.rowcount > 0


def user_tokens(db: Session, user_id: uuid.UUID) -> list[PushToken]:
    return list(
        db.scalars(select(PushToken).where(PushToken.user_id == user_id).order_by(PushToken.created_at))
    )


# ---------------------------------------------------------------- messages


def build_message(notification: Notification, patient_name: str | None = None) -> PushMessage:
    """Title, body and data of the push for one notification. Caregiver copies name the patient."""
    body = notification_service.describe(
        notification.type,
        notification.medicine_name,
        notification.slot_number,
        notification.patient_id,
        notification.details,
    )
    title = TITLES.get(notification.type, "MediCue")
    if notification.patient_id is not None and patient_name:
        body = body.replace("Your patient", patient_name, 1)
        title = f"{patient_name}: {title}"
    data = {"notification_id": notification.id, "type": notification.type}
    if notification.patient_id is not None:
        data["patient_id"] = str(notification.patient_id)
    if notification.scheduled_at is not None:
        data["scheduled_at"] = notification.scheduled_at.isoformat()
    return PushMessage(title=title, body=body, data=data)


def _send_to_phones(
    db: Session, sender: PushSender, tokens: list[PushToken], message: PushMessage
) -> list[Outcome]:
    """Send to each phone; phones FCM says are gone are deleted."""
    outcomes = []
    for token in tokens:
        outcome = sender.send(token.token, message)
        if outcome is Outcome.BAD_TOKEN:
            db.delete(token)
        outcomes.append(outcome)
    return outcomes


# ---------------------------------------------------------------- the job


def dispatch_pending(db: Session, sender: PushSender, now: datetime | None = None) -> dict[str, int]:
    """Push the oldest waiting notifications (at most PUSH_BATCH_SIZE) and stamp them.

    A notification whose every phone answered "busy" (or was unreachable) stays waiting and is tried on
    the next run, until it is PUSH_MAX_AGE_MINUTES old. Returns counts by what happened.
    """
    now = timeutil.utcnow() if now is None else now
    counts: Counter[str] = Counter()
    waiting = list(
        db.scalars(
            select(Notification)
            .where(Notification.pushed_at.is_(None))
            .order_by(Notification.created_at, Notification.id)
            .limit(settings.push_batch_size)
            .with_for_update(skip_locked=True)
        )
    )
    if not waiting:
        return dict(counts)

    phones: dict[uuid.UUID, list[PushToken]] = defaultdict(list)
    for token in db.scalars(
        select(PushToken)
        .where(PushToken.user_id.in_({n.user_id for n in waiting}))
        .order_by(PushToken.created_at)
    ):
        phones[token.user_id].append(token)
    patient_ids = {n.patient_id for n in waiting if n.patient_id is not None}
    names = (
        dict(db.execute(select(User.id, User.full_name).where(User.id.in_(patient_ids))).all())
        if patient_ids
        else {}
    )
    too_old = now - timedelta(minutes=settings.push_max_age_minutes)

    for notification in waiting:
        if notification.read_at is not None:
            notification.pushed_at = now
            counts["already_read"] += 1
            continue
        if notification.created_at < too_old:
            notification.pushed_at = now
            counts["too_old"] += 1
            continue
        tokens = phones[notification.user_id]
        if not tokens:
            notification.pushed_at = now
            counts["no_phone"] += 1
            continue
        message = build_message(notification, names.get(notification.patient_id))
        try:
            outcomes = _send_to_phones(db, sender, tokens, message)
        except PushConfigError:
            logger.exception("push stopped: fix the Firebase settings (docs/PUSH.md)")
            counts["config_error"] += 1
            break
        phones[notification.user_id] = [
            token for token, outcome in zip(tokens, outcomes, strict=True) if outcome is not Outcome.BAD_TOKEN
        ]
        counts.update(f"phone_{outcome}" for outcome in outcomes)
        if all(outcome is Outcome.RETRY for outcome in outcomes):
            counts["retry_later"] += 1
            continue
        notification.pushed_at = now
        counts["pushed"] += 1
    db.flush()
    return dict(counts)


def send_test(db: Session, user: User, sender: PushSender) -> dict[str, int]:
    """Send a test push to each of the user's phones now (no feed entry). Raises PushConfigError."""
    tokens = user_tokens(db, user.id)
    message = PushMessage(
        title="MediCue test",
        body="Push notifications work on this phone.",
        data={"type": "test"},
    )
    outcomes = _send_to_phones(db, sender, tokens, message)
    db.flush()
    return {
        "phones": len(tokens),
        "sent": outcomes.count(Outcome.SENT),
        "removed": outcomes.count(Outcome.BAD_TOKEN),
        "failed": len(outcomes) - outcomes.count(Outcome.SENT) - outcomes.count(Outcome.BAD_TOKEN),
    }
