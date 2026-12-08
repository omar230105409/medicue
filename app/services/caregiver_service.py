"""Caregiver links: a patient shares their dose data with another account.

Any account may act as a patient for its own data; access to someone else's data always needs a
`caregivers` row. Lookups that fail answer 404 so ids of other people are never confirmed.
Services never commit; the routers do.
"""

import hashlib
import hmac
import secrets
import uuid
from datetime import datetime, timedelta

from sqlalchemy import func, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, contains_eager

from app.config import settings
from app.core import timeutil
from app.exceptions import BadRequest, Conflict, NotFound
from app.models import Caregiver, CaregiverInvite, User


def _existing_link(db: Session, patient_id: uuid.UUID, caregiver_id: uuid.UUID) -> Caregiver | None:
    return db.scalar(
        select(Caregiver).where(Caregiver.patient_id == patient_id, Caregiver.caregiver_id == caregiver_id)
    )


def add_caregiver(db: Session, patient: User, email: str, notify_on_missed: bool = True) -> Caregiver:
    """Link the account registered under `email` (any case) as a caregiver of `patient`."""
    email = email.strip().lower()
    if email == patient.email.lower():
        raise BadRequest("You cannot add yourself as a caregiver.", code="CANNOT_ADD_SELF")
    caregiver = db.scalar(select(User).where(func.lower(User.email) == email))
    if caregiver is None:
        raise NotFound("No account uses this email.", code="USER_NOT_FOUND")
    return _link(db, patient, caregiver, notify_on_missed)


def _link(db: Session, patient: User, caregiver: User, notify_on_missed: bool = True) -> Caregiver:
    if _existing_link(db, patient.id, caregiver.id) is not None:
        raise Conflict("This person is already your caregiver.", code="ALREADY_LINKED")

    link = Caregiver(patient_id=patient.id, caregiver_id=caregiver.id, notify_on_missed=notify_on_missed)
    try:
        with db.begin_nested():  # two requests adding the same caregiver at the same moment
            db.add(link)
    except IntegrityError as exc:
        raise Conflict("This person is already your caregiver.", code="ALREADY_LINKED") from exc
    link.caregiver = caregiver
    link.patient = patient
    return link


def list_caregivers(db: Session, patient_id: uuid.UUID) -> list[Caregiver]:
    """The patient's caregivers, `caregiver` loaded, ordered by name."""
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


def list_patients(db: Session, caregiver_id: uuid.UUID) -> list[Caregiver]:
    """The patients this account looks after, `patient` loaded, ordered by name."""
    db.flush()
    return list(
        db.scalars(
            select(Caregiver)
            .join(Caregiver.patient)
            .options(contains_eager(Caregiver.patient))
            .where(Caregiver.caregiver_id == caregiver_id)
            .order_by(User.full_name, User.email)
        )
    )


def get_link_for(db: Session, user: User, link_id: uuid.UUID) -> Caregiver:
    """The link if `user` is its patient or its caregiver; otherwise 404."""
    link = db.get(Caregiver, link_id)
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
    """Either side may end the link; access stops at once."""
    link = get_link_for(db, user, link_id)
    db.delete(link)
    db.flush()


def ensure_caregiver_of(db: Session, caregiver: User, patient_id: uuid.UUID) -> User:
    """The patient, if `caregiver` is linked to them; otherwise 404 so the id is not confirmed."""
    link = _existing_link(db, patient_id, caregiver.id)
    if link is None:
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
    """`caregiver` enters a patient's code: link them. The code then can't be used again."""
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
    link = _link(db, patient, caregiver)
    invite.used_at = now
    invite.used_by = caregiver.id
    db.flush()
    return link
