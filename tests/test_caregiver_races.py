"""Two requests about the same caregiver link at the same moment, on real connections.

The other tests share one transaction, so they can't show this. Here `first` changes the link and keeps its
transaction open, a second request arrives and has to wait for the row, then `first` commits.
"""

import threading
import time
import uuid
from collections.abc import Callable, Iterator

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import delete, func, select, text

from app.core.security import create_access_token
from app.database import SessionLocal, engine
from app.main import app
from app.models import Caregiver, CaregiverInvite, Notification, User
from app.services import caregiver_service

CAREGIVERS = "/api/v1/caregivers"


@pytest.fixture
def pair() -> Iterator[tuple[User, User]]:
    """A patient and a caregiver that are really committed, removed again afterwards."""
    tag = uuid.uuid4().hex[:8]
    with SessionLocal() as db:
        patient = User(email=f"race-patient-{tag}@example.com", password_hash="x", full_name="Race Patient")
        carer = User(email=f"race-carer-{tag}@example.com", password_hash="x", full_name="Race Carer", role=2)
        db.add_all([patient, carer])
        db.commit()
    try:
        yield patient, carer
    finally:
        with SessionLocal() as db:
            db.execute(delete(User).where(User.id.in_([patient.id, carer.id])))
            db.commit()


@pytest.fixture
def link_id(pair) -> uuid.UUID:
    """A pending invite from the patient to the caregiver."""
    with SessionLocal() as db:
        link = caregiver_service.add_caregiver(db, db.get(User, pair[0].id), pair[1].email)
        db.commit()
        return link.id


def headers(user: User) -> dict[str, str]:
    return {"Authorization": f"Bearer {create_access_token(user.id, user.role)}"}


def wait_for_a_blocked_query(thread: threading.Thread) -> None:
    """Return once a query in this database waits for a lock (or the request already finished)."""
    blocked = text(
        "SELECT count(*) FROM pg_stat_activity "
        "WHERE datname = current_database() AND wait_event_type = 'Lock'"
    )
    deadline = time.monotonic() + 10
    while thread.is_alive() and time.monotonic() < deadline:
        with engine.connect() as connection:
            if connection.scalar(blocked):
                return
        time.sleep(0.02)


def race(first: Callable, method: str, path: str, user: User, **kwargs):
    """Run `first(db)`, send the request while that transaction is open, commit, return the response."""
    client = TestClient(app, raise_server_exceptions=False)
    responses = []
    request = threading.Thread(
        target=lambda: responses.append(
            client.request(method, f"{CAREGIVERS}{path}", headers=headers(user), **kwargs)
        )
    )
    with SessionLocal() as db:
        first(db)
        request.start()
        wait_for_a_blocked_query(request)
        db.commit()
    request.join(timeout=15)
    assert responses, "the second request never answered"
    return responses[0]


def test_accepting_an_invite_the_patient_withdraws_at_that_moment(pair, link_id):
    patient, carer = pair
    response = race(
        lambda db: caregiver_service.remove_link(db, patient, link_id), "POST", f"/{link_id}/accept", carer
    )
    assert response.status_code == 404, response.text
    assert response.json()["code"] == "LINK_NOT_FOUND"


def test_changing_alerts_on_a_link_that_is_removed_at_that_moment(pair, link_id):
    patient, carer = pair
    response = race(
        lambda db: caregiver_service.remove_link(db, patient, link_id),
        "PATCH",
        f"/{link_id}",
        carer,
        json={"notify_on_missed": False},
    )
    assert response.status_code == 404, response.text


def test_accepting_twice_at_once_keeps_the_first_answer(pair, link_id):
    patient, carer = pair
    response = race(
        lambda db: caregiver_service.accept_link(db, carer, link_id), "POST", f"/{link_id}/accept", carer
    )
    assert response.status_code == 200, response.text
    with SessionLocal() as db:
        link = db.get(Caregiver, link_id)
        note = db.get(Notification, f"caregiver_accepted:{link_id}")
        assert link.status == "accepted"
        assert link.accepted_at <= note.created_at  # the second request didn't move it


def test_typing_the_code_while_the_waiting_invite_is_withdrawn(pair, link_id):
    """The code is still valid consent from both sides, so it makes a new link."""
    patient, carer = pair
    with SessionLocal() as db:
        code, _ = caregiver_service.create_invite(db, patient)
        db.commit()

    response = race(
        lambda db: caregiver_service.remove_link(db, patient, link_id),
        "POST",
        "/accept",
        carer,
        json={"code": code},
    )

    assert response.status_code == 201, response.text
    with SessionLocal() as db:
        links = list(db.scalars(select(Caregiver).where(Caregiver.patient_id == patient.id)))
        assert [link.status for link in links] == ["accepted"]
        used = select(func.count()).where(
            CaregiverInvite.patient_id == patient.id, CaregiverInvite.used_by == carer.id
        )
        assert db.scalar(used) == 1
