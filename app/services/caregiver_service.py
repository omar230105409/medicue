"""Caregiver links: a patient shares their dose data with another account.

Any account may act as a patient for its own data; access to someone else's data always needs an
ACCEPTED `caregivers` row. A patient's invite (POST /caregivers) starts 'pending'; the caregiver accepts
it (POST /caregivers/{link_id}/accept) or declines it (DELETE /caregivers/{link_id}). Until then the
caregiver sees nothing and gets no alerts. Lookups that fail answer 404 so ids of other people are never
confirmed.
Services never commit; the routers do.
"""

import hashlib
import hmac
import secrets
import uuid
from datetime import datetime, timedelta

from sqlalchemy import delete, func, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, contains_eager

from app.config import settings
from app.core import timeutil
from app.exceptions import BadRequest, Conflict, NotFound
from app.models import Caregiver, CaregiverInvite, Notification, User
from app.services import notification_service

PENDING = "pending"
ACCEPTED = "accepted"


def _existing_link(db: Session, patient_id: uuid.UUID, caregiver_id: uuid.UUID) -> Caregiver | None:
    return db.scalar(
        select(Caregiver).where(Caregiver.patient_id == patient_id, Caregiver.caregiver_id == caregiver_id)
    )


def _locked_link(db: Session, link_id: uuid.UUID) -> Caregiver | None:
    """The link as it is now, locked until the transaction ends; None if it doesn't exist (any more).

    Accepting, changing and ending a link all go through here: a second request about the same link waits
    for the first and then sees what it did, instead of writing to a row that is gone (a 500)."""
    return db.scalar(
        select(Caregiver)
        .where(Caregiver.id == link_id)
        .with_for_update()
        .execution_options(populate_existing=True)
    )


def add_caregiver(db: Session, patient: User, email: str, notify_on_missed: bool = True) -> Caregiver:
    """Invite the account registered under `email` (any case) to be a caregiver of `patient`.

    The link starts 'pending' and the caregiver gets a `caregiver_invite` notification. Inviting someone
    who already has a pending invite or an accepted link from this patient conflicts."""
    email = email.strip().lower()
    if email == patient.email.lower():
        raise BadRequest("You cannot add yourself as a caregiver.", code="CANNOT_ADD_SELF")
    caregiver = db.scalar(select(User).where(func.lower(User.email) == email))
    if caregiver is None:
        raise NotFound("No account uses this email.", code="USER_NOT_FOUND")
    return _link(db, patient, caregiver, notify_on_missed)


def _link(
    db: Session, patient: User, caregiver: User, notify_on_missed: bool = True, accepted: bool = False
) -> Caregiver:
    """A new link. By email it starts 'pending' and the caregiver is asked; from an invite code the
    caregiver already agreed (they typed the patient's code), so it starts 'accepted'."""
    if _existing_link(db, patient.id, caregiver.id) is not None:
        raise Conflict("This person is already your caregiver.", code="ALREADY_LINKED")

    link = Caregiver(
        patient_id=patient.id,
        caregiver_id=caregiver.id,
        notify_on_missed=notify_on_missed,
        status=ACCEPTED if accepted else PENDING,
        created_at=timeutil.utcnow(),
    )
    if accepted:
        link.accepted_at = link.created_at
    try:
        with db.begin_nested():  # two requests adding the same caregiver at the same moment
            db.add(link)
    except IntegrityError as exc:
        raise Conflict("This person is already your caregiver.", code="ALREADY_LINKED") from exc
    link.caregiver = caregiver
    link.patient = patient
    if accepted:
        notification_service.notify_caregiver_accepted(db, link)
    else:
        notification_service.notify_caregiver_invite(db, link)
    return link


def list_caregivers(db: Session, patient_id: uuid.UUID) -> list[Caregiver]:
    """The patient's caregivers, pending invites included (see `status`), `caregiver` loaded, by name."""
    db.flush()
    return list(
        db.scalars(
            select(Caregiver)
            .join(Caregiver.caregiver)
            .options(contains_eager(Caregiver.caregiver))
            .where(Caregiver.patient_id == patient_id)
            .order_by(User.full_name, User.email)
        )
    )


def _links_as_caregiver(db: Session, caregiver_id: uuid.UUID, status: str) -> list[Caregiver]:
    db.flush()
    return list(
        db.scalars(
            select(Caregiver)
            .join(Caregiver.patient)
            .options(contains_eager(Caregiver.patient))
            .where(Caregiver.caregiver_id == caregiver_id, Caregiver.status == status)
            .order_by(User.full_name, User.email)
        )
    )


def list_patients(db: Session, caregiver_id: uuid.UUID) -> list[Caregiver]:
    """The patients this account looks after (accepted links only), `patient` loaded, by name."""
    return _links_as_caregiver(db, caregiver_id, ACCEPTED)


def list_invites(db: Session, caregiver_id: uuid.UUID) -> list[Caregiver]:
    """Invites waiting for this account to accept or decline, `patient` loaded, by name."""
    return _links_as_caregiver(db, caregiver_id, PENDING)


def accept_link(db: Session, caregiver: User, link_id: uuid.UUID) -> Caregiver:
    """The invited caregiver accepts. Only they can; for anyone else the link is not found. Accepting an
    already accepted link changes nothing. The patient gets a `caregiver_accepted` notification."""
    link = _locked_link(db, link_id)
    if link is None or link.caregiver_id != caregiver.id:
        raise NotFound("Caregiver link not found.", code="LINK_NOT_FOUND")
    if link.status != ACCEPTED:
        link.status = ACCEPTED
        link.accepted_at = timeutil.utcnow()
        db.flush()
        notification_service.notify_caregiver_accepted(db, link)
    return link


def get_link_for(db: Session, user: User, link_id: uuid.UUID) -> Caregiver:
    """The link, locked for a change, if `user` is its patient or its caregiver; otherwise 404."""
    link = _locked_link(db, link_id)
    if link is None or user.id not in (link.patient_id, link.caregiver_id):
        raise NotFound("Caregiver link not found.", code="LINK_NOT_FOUND")
    return link


def update_link(db: Session, user: User, link_id: uuid.UUID, notify_on_missed: bool) -> Caregiver:
    """Either side may turn missed-dose alerts on or off."""
    link = get_link_for(db, user, link_id)
    link.notify_on_missed = notify_on_missed
    db.flush()
    return link


def remove_link(db: Session, user: User, link_id: uuid.UUID) -> None:
    """Either side may end the link; access stops at once. On a pending link this is how the caregiver
    declines, or the patient cancels, the invite. The caregiver's invite notification goes too: it asks
    "Accept or decline" and there is nothing left to answer."""
    link = get_link_for(db, user, link_id)
    db.execute(delete(Notification).where(Notification.id == f"caregiver_invite:{link.id}"))
    db.delete(link)
    db.flush()


def ensure_caregiver_of(db: Session, caregiver: User, patient_id: uuid.UUID) -> User:
    """The patient, if `caregiver` has an accepted link to them; otherwise 404 so the id is not
    confirmed. A pending invite gives no access."""
    link = _existing_link(db, patient_id, caregiver.id)
    if link is None or link.status != ACCEPTED:
        raise NotFound("Patient not found.", code="PATIENT_NOT_FOUND")
    return link.patient


# ---------------------------------------------------------------- invite codes (migration 0011)

INVITE_HOURS = 48
INVITE_ALPHABET = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"  # no 0/O or 1/I, easy to read out
INVITE_LENGTH = 8  # 32**8 ~ 10**12 codes; accepting is also rate-limited


def hash_invite_code(code: str) -> str:
    """Keyed hash of a normalized code, so a leaked table can't be turned back into codes."""
    return hmac.new(
        settings.jwt_secret.encode(), b"caregiver-invite:" + code.encode(), hashlib.sha256
    ).hexdigest()


def normalize_invite_code(code: str) -> str:
    """What the caregiver typed, without spaces or dashes, in capitals."""
    return "".join(ch for ch in code.upper() if ch.isalnum())


def create_invite(db: Session, patient: User, now: datetime | None = None) -> tuple[str, CaregiverInvite]:
    """A new code for `patient` (returned once, shown as ABCD-EFGH). Their older unused codes stop working."""
    now = timeutil.utcnow() if now is None else now
    cancel_invites(db, patient, now)
    code = "".join(secrets.choice(INVITE_ALPHABET) for _ in range(INVITE_LENGTH))
    invite = CaregiverInvite(
        patient_id=patient.id,
        code_hash=hash_invite_code(code),
        expires_at=now + timedelta(hours=INVITE_HOURS),
    )
    db.add(invite)
    db.flush()
    return f"{code[:4]}-{code[4:]}", invite


def cancel_invites(db: Session, patient: User, now: datetime | None = None) -> None:
    """Stop the patient's unused codes from working."""
    now = timeutil.utcnow() if now is None else now
    db.execute(
        update(CaregiverInvite)
        .where(
            CaregiverInvite.patient_id == patient.id,
            CaregiverInvite.used_at.is_(None),
            CaregiverInvite.expires_at > now,
        )
        .values(expires_at=now)
    )


def accept_invite(db: Session, caregiver: User, code: str, now: datetime | None = None) -> Caregiver:
    """`caregiver` enters a patient's code: link them, already accepted (typing the code is the caregiver's
    consent), and tell the patient. The code then can't be used again."""
    now = timeutil.utcnow() if now is None else now
    invite = db.scalar(
        select(CaregiverInvite)
        .where(CaregiverInvite.code_hash == hash_invite_code(normalize_invite_code(code)))
        .with_for_update()
    )
    if invite is None or invite.used_at is not None or invite.expires_at <= now:
        raise BadRequest(
            "This code is wrong, used or expired. Ask the patient for a new one.", code="INVALID_INVITE"
        )
    if invite.patient_id == caregiver.id:
        raise BadRequest("You cannot add yourself as a caregiver.", code="CANNOT_ADD_SELF")
    patient = db.get(User, invite.patient_id)
    existing = _existing_link(db, invite.patient_id, caregiver.id)
    if existing is not None:
        existing = _locked_link(db, existing.id)  # None if it was ended a moment ago: link them anew
    if existing is not None and existing.status == PENDING:
        # The patient had already invited them by email and that invite is still waiting. Typing the
        # code is the same consent, so accept that link instead of refusing with "already your
        # caregiver", which left them stuck: the link gave no access and the code was never used.
        link = accept_link(db, caregiver, existing.id)
    else:
        # An accepted link still refuses, and _link leaves the code unused, so a code typed by the
        # wrong person (or twice) is not burned.
        link = _link(db, patient, caregiver, accepted=True)
    invite.used_at = now
    invite.used_by = caregiver.id
    db.flush()
    return link
