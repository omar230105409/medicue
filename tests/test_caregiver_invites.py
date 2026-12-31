"""Caregiver invite codes (migration 0011): the patient makes a code, the caregiver enters it."""

from datetime import timedelta

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from app.core.rate_limit import limiter
from app.exceptions import BadRequest
from app.models import Caregiver, CaregiverInvite, Notification
from app.services import caregiver_service
from tests.conftest import PASSWORD, make_user

CAREGIVERS = "/api/v1/caregivers"


def login(client, email: str) -> dict:
    response = client.post("/api/v1/auth/login", json={"email": email, "password": PASSWORD})
    return {"Authorization": f"Bearer {response.json()['access_token']}"}


@pytest.fixture
def carer(db):
    return make_user(db, email="carer@example.com", role=2)


@pytest.fixture
def carer_headers(client, carer) -> dict:
    return login(client, carer.email)


def invite(client, headers) -> dict:
    response = client.post(f"{CAREGIVERS}/invites", headers=headers)
    assert response.status_code == 201, response.text
    return response.json()


def accept(client, headers, code: str):
    return client.post(f"{CAREGIVERS}/accept", json={"code": code}, headers=headers)


def test_a_caregiver_links_with_the_patients_code(
    frozen_now, db, client, user, auth_headers, carer, carer_headers
):
    created = invite(client, auth_headers)
    assert len(created["code"]) == 9 and created["code"][4] == "-"
    assert created["expires_at"] == (frozen_now + timedelta(hours=48)).isoformat().replace("+00:00", "Z")

    response = accept(client, carer_headers, created["code"])

    assert response.status_code == 201, response.text
    assert response.json()["patient"]["id"] == str(user.id)
    assert response.json()["notify_on_missed"] is True
    seen = client.get(f"{CAREGIVERS}/patients/{user.id}/doses/today", headers=carer_headers)
    assert seen.status_code == 200
    stored = db.scalar(select(CaregiverInvite))
    assert stored.code_hash != created["code"] and created["code"].replace("-", "") not in stored.code_hash
    assert stored.used_by == carer.id


@pytest.mark.parametrize(
    "typed", [lambda c: c.lower(), lambda c: c.replace("-", " "), lambda c: c.replace("-", "")]
)
def test_the_code_can_be_typed_loosely(client, auth_headers, carer_headers, typed):
    code = invite(client, auth_headers)["code"]
    assert accept(client, carer_headers, typed(code)).status_code == 201


def test_a_code_works_once(db, client, auth_headers, carer_headers):
    code = invite(client, auth_headers)["code"]
    assert accept(client, carer_headers, code).status_code == 201
    other = make_user(db, email="nurse@example.com", role=2)

    response = accept(client, login(client, other.email), code)
    assert response.status_code == 400
    assert response.json()["code"] == "INVALID_INVITE"


def test_a_code_expires_after_48_hours(db, client, user, carer):
    code, invite_row = caregiver_service.create_invite(db, user)
    db.commit()
    with pytest.raises(BadRequest) as error:
        caregiver_service.accept_invite(db, carer, code, now=invite_row.expires_at)
    assert error.value.code == "INVALID_INVITE"
    assert caregiver_service.accept_invite(db, carer, code, now=invite_row.expires_at - timedelta(seconds=1))


def test_a_new_code_cancels_the_old_one(client, auth_headers, carer_headers):
    old = invite(client, auth_headers)["code"]
    new = invite(client, auth_headers)["code"]
    assert accept(client, carer_headers, old).json()["code"] == "INVALID_INVITE"
    assert accept(client, carer_headers, new).status_code == 201


def test_the_patient_can_cancel_their_code(client, auth_headers, carer_headers):
    code = invite(client, auth_headers)["code"]
    assert client.delete(f"{CAREGIVERS}/invites", headers=auth_headers).status_code == 204
    assert accept(client, carer_headers, code).json()["code"] == "INVALID_INVITE"


def test_cancelling_leaves_used_codes_and_other_patients_alone(
    db, client, user, auth_headers, carer, carer_headers
):
    other = make_user(db, email="other@example.com")
    other_code = invite(client, login(client, other.email))["code"]
    used = invite(client, auth_headers)["code"]
    assert accept(client, carer_headers, used).status_code == 201

    assert client.delete(f"{CAREGIVERS}/invites", headers=auth_headers).status_code == 204

    assert accept(client, carer_headers, other_code).status_code == 201
    assert db.scalar(select(CaregiverInvite).where(CaregiverInvite.patient_id == user.id)).used_by == carer.id


def test_wrong_code(client, carer_headers):
    response = accept(client, carer_headers, "ABCD-EFGH")
    assert response.status_code == 400
    assert response.json()["code"] == "INVALID_INVITE"


@pytest.mark.parametrize("code", ["ABC", "A" * 21])
def test_code_length_is_checked(client, carer_headers, code):
    assert accept(client, carer_headers, code).status_code == 422


def test_a_code_link_starts_accepted_and_tells_the_patient(
    db, client, user, auth_headers, carer, carer_headers
):
    """Typing the patient's code is the caregiver's consent (migration 0012): no pending invite to answer."""
    assert accept(client, carer_headers, invite(client, auth_headers)["code"]).status_code == 201
    link = db.scalar(select(Caregiver).where(Caregiver.caregiver_id == carer.id))
    assert link.status == "accepted" and link.accepted_at is not None
    kinds = {n.type: n.user_id for n in db.scalars(select(Notification))}
    assert kinds == {"caregiver_accepted": user.id}
    assert client.get(f"{CAREGIVERS}/invites", headers=carer_headers).json() == []


def test_you_cannot_accept_your_own_code(client, auth_headers):
    code = invite(client, auth_headers)["code"]
    response = accept(client, auth_headers, code)
    assert response.status_code == 400
    assert response.json()["code"] == "CANNOT_ADD_SELF"


def test_the_code_accepts_an_invite_the_same_person_is_already_waiting_on(
    db, client, user, auth_headers, carer, carer_headers
):
    """Invited by email, then given the code before opening the invite.

    Typing the code is the same consent, so it accepts the link that is waiting. Refusing with
    "already your caregiver" left them stuck for good: the pending link gave no access, and the
    code was never used up, so trying again changed nothing.
    """
    caregiver_service.add_caregiver(db, user, carer.email)
    db.commit()
    code = invite(client, auth_headers)["code"]

    response = accept(client, carer_headers, code)

    assert response.status_code == 201
    assert response.json()["status"] == "accepted"
    links = db.scalars(select(Caregiver)).all()
    assert len(links) == 1
    assert links[0].status == "accepted"
    assert db.scalar(select(CaregiverInvite)).used_at is not None


def test_an_accepted_caregiver_gets_409_and_the_code_stays_usable(
    db, client, user, auth_headers, carer, carer_headers
):
    """Already a caregiver: the code is somebody else's, so it must survive being typed here."""
    link = caregiver_service.add_caregiver(db, user, carer.email)
    caregiver_service.accept_link(db, carer, link.id)
    db.commit()
    code = invite(client, auth_headers)["code"]

    response = accept(client, carer_headers, code)

    assert response.status_code == 409
    assert response.json()["code"] == "ALREADY_LINKED"
    assert db.scalar(select(CaregiverInvite)).used_at is None
    assert len(db.scalars(select(Caregiver)).all()) == 1


def test_guessing_is_rate_limited(client, carer_headers):
    limiter.enabled = True
    codes = [accept(client, carer_headers, "ABCD-EFGH").status_code for _ in range(11)]
    assert codes == [400] * 10 + [429]


def test_making_codes_is_limited_per_account_not_per_address(client, auth_headers, carer_headers):
    """People behind one Wi-Fi share an address: one of them must not use up everybody's codes."""
    limiter.enabled = True
    codes = [client.post(f"{CAREGIVERS}/invites", headers=auth_headers).status_code for _ in range(11)]
    assert codes == [201] * 10 + [429]

    assert client.post(f"{CAREGIVERS}/invites", headers=carer_headers).status_code == 201
    elsewhere = TestClient(client.app, client=("203.0.113.9", 50000))
    assert elsewhere.post(f"{CAREGIVERS}/invites", headers=auth_headers).status_code == 429


@pytest.mark.parametrize(
    ("method", "path"), [("post", "/invites"), ("delete", "/invites"), ("post", "/accept")]
)
def test_login_required(client, method, path):
    assert getattr(client, method)(f"{CAREGIVERS}{path}").status_code == 401
