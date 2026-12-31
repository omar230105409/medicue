"""Phone push notifications (plan T2-1, docs/PUSH.md).

The in-app feed (`notifications` table) stays the single source of truth: every writer keeps calling
`notification_service.create_notification`. The `push_notifications` job then sends each new row to the
phones of its user and stamps `pushed_at`, so

* a push goes out once (the row is stamped in the transaction of the run that sent it; only a failed
  commit right after sending would repeat it on the next run),
* an alert written by the API, a job or the camera all reach the phone the same way,
* a notification already read in the app (e.g. "Did you take it?" answered) is not pushed,
* old rows (worker down for hours) are stamped without a push: they stay in the feed only,
* a caregiver alert is not pushed once the caregiver link is gone.

Only one run happens at a time (the job's advisory lock), so rows are not locked while waiting on
Firebase: marking alerts read in the app never waits for a slow push. Each run stops after
PUSH_RUN_SECONDS; what's left waits for the next run.

Services never commit; routers and jobs do.
"""

import logging
import time
import uuid
from collections import Counter, defaultdict
from collections.abc import Callable
from datetime import datetime, timedelta

from sqlalchemy import delete, select, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from app.config import settings
from app.core import timeutil
from app.models import Caregiver, Notification, PushToken, User
from app.services.notification_service import STRIP_REASONS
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
    "caregiver_invite": "Caregiver invite",
    "caregiver_accepted": "Caregiver added",
}

# Push text names neither the medicine nor the patient: a push can show on a locked phone, and a
# medicine name tells anyone who glances at it about the person's health. The app shows the details
# after unlocking (the feed has them).
BODIES = {
    "dose_due": "It's time for a dose. Open MediCue to see which medicine.",
    "dose_missed": "You missed a dose. Open MediCue to see which medicine.",
    "low_supply": "A medicine is running low. Open MediCue to see which one.",
    "device_offline": "Your MediCue bottle is offline. Check its power and Wi-Fi.",
    "dose_unconfirmed": "Did you take your dose? Open MediCue to confirm.",
    "wrong_slot": "That may not be the medicine that's due. Open MediCue to check.",
    "strip_unreadable": "A strip couldn't be read. Open MediCue to see what to do.",
    "possible_double_dose": "More than one dose may have left the bottle. Open MediCue for details.",
    "caregiver_accepted": "Your caregiver accepted your invite. Open MediCue for details.",
}
CAREGIVER_BODIES = {
    "caregiver_missed": "One of your patients missed a dose. Open MediCue for details.",
    "possible_double_dose": "One of your patients may have taken a double dose. Open MediCue for details.",
    "caregiver_invite": "Someone asked you to be their caregiver. Open MediCue to accept or decline.",
}
# low_supply from the camera (details.reason): a strip to check, not a pill count.
STRIP_TITLE = "Check a strip"
STRIP_BODY = "A strip looks empty or almost empty. Open MediCue to see which slot."
GENERIC_BODY = "You have a new alert. Open MediCue for details."
CAREGIVER_GENERIC_BODY = "There's a new alert about one of your patients. Open MediCue for details."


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


def purge_stale_tokens(db: Session, now: datetime | None = None) -> int:
    """Forget phones not registered again for longer than a login lasts (the app re-registers on every
    start and resume): their owner is logged out there, or the phone is gone."""
    now = timeutil.utcnow() if now is None else now
    cutoff = now - timedelta(days=settings.refresh_token_expire_days)
    return db.execute(delete(PushToken).where(PushToken.last_seen_at < cutoff)).rowcount


def user_tokens(db: Session, user_id: uuid.UUID) -> list[PushToken]:
    return list(
        db.scalars(select(PushToken).where(PushToken.user_id == user_id).order_by(PushToken.created_at))
    )


# ---------------------------------------------------------------- messages


def build_message(notification: Notification) -> PushMessage:
    """Title, body and data of the push for one notification: the kind of alert, never the medicine or
    the patient (see BODIES)."""
    title = TITLES.get(notification.type, "MediCue")
    if notification.patient_id is not None:
        body = CAREGIVER_BODIES.get(notification.type, CAREGIVER_GENERIC_BODY)
    else:
        body = BODIES.get(notification.type, GENERIC_BODY)
    if notification.type == "low_supply" and (notification.details or {}).get("reason") in STRIP_REASONS:
        title, body = STRIP_TITLE, STRIP_BODY
    data = {"notification_id": notification.id, "type": notification.type}
    if notification.patient_id is not None:
        data["patient_id"] = str(notification.patient_id)
    if notification.scheduled_at is not None:
        data["scheduled_at"] = notification.scheduled_at.isoformat()
    return PushMessage(title=title, body=body, data=data)


def _send_to_phones(
    db: Session, sender: PushSender, tokens: list[PushToken], message: PushMessage
) -> tuple[list[Outcome], PushConfigError | None]:
    """Send to each phone; phones FCM says are gone are deleted.

    Returns the outcome per phone tried, and the PushConfigError that stopped the sending (our Firebase
    credentials don't work: every other phone would fail the same way), if any. A surprise error on one
    phone counts as RETRY, so it can't undo what was already sent.
    """
    outcomes: list[Outcome] = []
    for token in tokens:
        try:
            outcome = sender.send(token.token, message)
        except PushConfigError as exc:
            return outcomes, exc
        except Exception:
            logger.exception("push to one phone failed unexpectedly; it is tried again on the next run")
            outcome = Outcome.RETRY
        if outcome is Outcome.BAD_TOKEN:
            db.delete(token)
        outcomes.append(outcome)
    return outcomes, None


# ---------------------------------------------------------------- the job


def _link_allows(status: str | None, notification_type: str) -> bool:
    """Whether a caregiver with this link status (None = no link) may get a push about the patient."""
    if status is None:
        return False
    return status == "accepted" or notification_type == "caregiver_invite"


def dispatch_pending(
    db: Session,
    sender: PushSender,
    now: datetime | None = None,
    clock: Callable[[], float] = time.monotonic,
) -> dict[str, int]:
    """Push the oldest waiting notifications (at most PUSH_BATCH_SIZE, for at most PUSH_RUN_SECONDS) and
    stamp them.

    A notification whose every phone answered "busy" (or was unreachable) stays waiting and is tried on
    the next run, until it is PUSH_MAX_AGE_MINUTES old. Returns counts by what happened.
    """
    now = timeutil.utcnow() if now is None else now
    stop_at = clock() + settings.push_run_seconds
    counts: Counter[str] = Counter()
    waiting = list(
        db.scalars(
            select(Notification)
            .where(Notification.pushed_at.is_(None))
            .order_by(Notification.created_at, Notification.id)
            .limit(settings.push_batch_size)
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
    # (patient, caregiver) -> link status. A pending link only lets its own invite through: alerts about a
    # patient need an accepted link (migration 0012).
    links = (
        {
            (patient_id, caregiver_id): status
            for patient_id, caregiver_id, status in db.execute(
                select(Caregiver.patient_id, Caregiver.caregiver_id, Caregiver.status).where(
                    Caregiver.patient_id.in_(patient_ids)
                )
            ).tuples()
        }
        if patient_ids
        else {}
    )
    too_old = now - timedelta(minutes=settings.push_max_age_minutes)

    done: list[str] = []
    for notification in waiting:
        if clock() >= stop_at:
            counts["time_up"] += 1  # the rest waits for the next run
            break
        if notification.read_at is not None:
            done.append(notification.id)
            counts["already_read"] += 1
            continue
        if notification.created_at < too_old:
            done.append(notification.id)
            counts["too_old"] += 1
            continue
        if notification.patient_id is not None and not _link_allows(
            links.get((notification.patient_id, notification.user_id)), notification.type
        ):
            done.append(notification.id)  # the caregiver link was removed meanwhile, or isn't accepted
            counts["unlinked"] += 1
            continue
        tokens = phones[notification.user_id]
        if not tokens:
            done.append(notification.id)
            counts["no_phone"] += 1
            continue
        message = build_message(notification)
        outcomes, config_error = _send_to_phones(db, sender, tokens, message)
        phones[notification.user_id] = [
            token
            for token, outcome in zip(tokens, outcomes, strict=False)
            if outcome is not Outcome.BAD_TOKEN
        ] + tokens[len(outcomes) :]
        counts.update(f"phone_{outcome}" for outcome in outcomes)
        sent = Outcome.SENT in outcomes
        if config_error is not None:
            logger.error("push stopped: fix the Firebase settings (docs/PUSH.md): %s", config_error)
            counts["config_error"] += 1
            if sent:  # some phones already have it: never send it to them again
                done.append(notification.id)
                counts["pushed"] += 1
            break
        if all(outcome is Outcome.RETRY for outcome in outcomes):
            counts["retry_later"] += 1
            continue
        done.append(notification.id)
        counts["pushed"] += 1
    # By id, not on the loaded rows: one deleted meanwhile (invite withdrawn, account deleted) is skipped
    # instead of failing the whole run, which would push everything again.
    if done:
        db.execute(update(Notification).where(Notification.id.in_(done)).values(pushed_at=now))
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
    outcomes, config_error = _send_to_phones(db, sender, tokens, message)
    if config_error is not None:
        raise config_error
    db.flush()
    return {
        "phones": len(tokens),
        "sent": outcomes.count(Outcome.SENT),
        "removed": outcomes.count(Outcome.BAD_TOKEN),
        "failed": len(outcomes) - outcomes.count(Outcome.SENT) - outcomes.count(Outcome.BAD_TOKEN),
    }
