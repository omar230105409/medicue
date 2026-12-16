"""Caregiver links: a patient shares their dose data with another account.

Any account may act as a patient for its own data; access to someone else's data always needs an
ACCEPTED `caregivers` row. A patient's invite (POST /caregivers) starts 'pending'; the caregiver accepts
it (POST /caregivers/{link_id}/accept) or declines it (DELETE /caregivers/{link_id}). Until then the
caregiver sees nothing and gets no alerts. Lookups that fail answer 404 so ids of other people are never
confirmed.
Services never commit; the routers do.
"""

import uuid

from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, contains_eager

from app.core import timeutil
from app.exceptions import BadRequest, Conflict, NotFound
from app.models import Caregiver, User
from app.services import notification_service

PENDING = "pending"
ACCEPTED = "accepted"


def _existing_link(db: Session, patient_id: uuid.UUID, caregiver_id: uuid.UUID) -> Caregiver | None:
    return db.scalar(
        select(Caregiver).where(Caregiver.patient_id == patient_id, Caregiver.caregiver_id == caregiver_id)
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
    if _existing_link(db, patient.id, caregiver.id) is not None:
        raise Conflict("This person is already your caregiver.", code="ALREADY_LINKED")

    link = Caregiver(
        patient_id=patient.id,
        caregiver_id=caregiver.id,
        notify_on_missed=notify_on_missed,
        status=PENDING,
        created_at=timeutil.utcnow(),
    )
    try:
        with db.begin_nested():  # two requests adding the same caregiver at the same moment
            db.add(link)
    except IntegrityError as exc:
        raise Conflict("This person is already your caregiver.", code="ALREADY_LINKED") from exc
    link.caregiver = caregiver
    link.patient = patient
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


def accept_invite(db: Session, caregiver: User, link_id: uuid.UUID) -> Caregiver:
    """The invited caregiver accepts. Only they can; for anyone else the link is not found. Accepting an
    already accepted link changes nothing. The patient gets a `caregiver_accepted` notification."""
    link = db.get(Caregiver, link_id)
    if link is None or link.caregiver_id != caregiver.id:
        raise NotFound("Caregiver link not found.", code="LINK_NOT_FOUND")
    if link.status != ACCEPTED:
        link.status = ACCEPTED
        link.accepted_at = timeutil.utcnow()
        db.flush()
        notification_service.notify_caregiver_accepted(db, link)
    return link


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
    """Either side may end the link; access stops at once. On a pending link this is how the caregiver
    declines, or the patient cancels, the invite."""
    link = get_link_for(db, user, link_id)
    db.delete(link)
    db.flush()


def ensure_caregiver_of(db: Session, caregiver: User, patient_id: uuid.UUID) -> User:
    """The patient, if `caregiver` has an accepted link to them; otherwise 404 so the id is not
    confirmed. A pending invite gives no access."""
    link = _existing_link(db, patient_id, caregiver.id)
    if link is None or link.status != ACCEPTED:
        raise NotFound("Patient not found.", code="PATIENT_NOT_FOUND")
    return link.patient
