"""Caregiver consent (migration 0012): an invite stays pending until the caregiver accepts it."""

import uuid
from collections.abc import Iterator

import pytest
from alembic import command
from sqlalchemy import inspect, select, text

from app.database import engine
from app.models import Caregiver, Notification
from app.services import notification_service
from tests.conftest import PASSWORD, alembic_config, make_user

CAREGIVERS = "/api/v1/caregivers"


def login(client, user) -> dict[str, str]:
    response = client.post("/api/v1/auth/login", json={"email": user.email, "password": PASSWORD})
    assert response.status_code == 200, response.text
    return {"Authorization": f"Bearer {response.json()['access_token']}"}


@pytest.fixture
def carer(db):
    carer = make_user(db, email="carer@example.com", role=2)
    carer.full_name = "Sara Carer"
    db.commit()
    return carer


@pytest.fixture
def invite(client, db, user, auth_headers, carer) -> dict:
    user.full_name = "Mona Patient"
    db.commit()
    response = client.post(CAREGIVERS, json={"email": carer.email}, headers=auth_headers)
    assert response.status_code == 201, response.text
    return response.json()


def test_invite_starts_pending(invite, db):
    assert invite["status"] == "pending"
    assert invite["accepted_at"] is None
    assert invite["created_at"] is not None
    link = db.get(Caregiver, uuid.UUID(invite["id"]))
    assert link.status == "pending"


def test_patient_sees_pending_invite_in_their_list(client, auth_headers, invite):
    body = client.get(CAREGIVERS, headers=auth_headers).json()
    assert [(item["id"], item["status"]) for item in body] == [(invite["id"], "pending")]


def test_caregiver_gets_invite_notification_and_list(client, db, user, carer, invite):
    headers = login(client, carer)
    invites = client.get(f"{CAREGIVERS}/invites", headers=headers).json()
    assert [(item["id"], item["status"], item["patient"]["id"]) for item in invites] == [
        (invite["id"], "pending", str(user.id))
    ]
    assert client.get(f"{CAREGIVERS}/patients", headers=headers).json() == []

    notes = client.get("/api/v1/notifications", headers=headers).json()
    note = next(item for item in notes if item["type"] == "caregiver_invite")
    assert note["id"] == f"caregiver_invite:{invite['id']}"
    assert note["patient_id"] == str(user.id)
    assert note["details"] == {"patient_name": "Mona Patient"}
    assert note["message"] == "Mona Patient asked you to be their caregiver. Accept or decline."


def test_a_waiting_invite_does_not_show_the_patients_phone_number(client, db, user, carer, invite):
    """A pending link is meant to give no more than no link at all.

    One wrong character in the email sends the invite to a stranger, and a stranger who never
    accepts (or who declines) should not come away with the patient's phone number.
    """
    user.phone_number = "+201234567890"
    db.commit()
    headers = login(client, carer)

    waiting = client.get(f"{CAREGIVERS}/invites", headers=headers).json()[0]

    assert set(waiting["patient"]) == {"id", "full_name", "email"}
    assert "+201234567890" not in str(waiting)

    # The same link through PATCH, the other way a caregiver can read it back.
    patched = client.patch(
        f"{CAREGIVERS}/{invite['id']}", headers=headers, json={"notify_on_missed": False}
    ).json()
    assert "phone_number" not in patched["patient"]

    # Once accepted, the patient has chosen them and contact details are shared.
    client.post(f"{CAREGIVERS}/{invite['id']}/accept", headers=headers)
    linked = client.get(f"{CAREGIVERS}/patients", headers=headers).json()[0]
    assert linked["patient"]["phone_number"] == "+201234567890"


@pytest.mark.parametrize("path", ["/doses/today", "/doses", "/adherence"])
def test_pending_invite_gives_no_access(client, user, carer, invite, path):
    response = client.get(f"{CAREGIVERS}/patients/{user.id}{path}", headers=login(client, carer))
    assert response.status_code == 404
    assert response.json()["code"] == "PATIENT_NOT_FOUND"


def test_accept_gives_access_and_tells_the_patient(client, db, user, auth_headers, carer, invite):
    headers = login(client, carer)
    response = client.post(f"{CAREGIVERS}/{invite['id']}/accept", headers=headers)

    assert response.status_code == 200, response.text
    body = response.json()
    assert body["status"] == "accepted"
    assert body["accepted_at"] is not None
    assert body["patient"]["id"] == str(user.id)
    assert client.get(f"{CAREGIVERS}/invites", headers=headers).json() == []
    assert [item["id"] for item in client.get(f"{CAREGIVERS}/patients", headers=headers).json()] == [
        invite["id"]
    ]
    assert client.get(f"{CAREGIVERS}/patients/{user.id}/doses/today", headers=headers).status_code == 200

    invite_note = db.get(Notification, f"caregiver_invite:{invite['id']}")
    db.refresh(invite_note)
    assert invite_note.read_at is not None
    notes = client.get("/api/v1/notifications", headers=auth_headers).json()
    accepted = next(item for item in notes if item["type"] == "caregiver_accepted")
    assert accepted["message"] == "Sara Carer accepted your invite and can now see your doses."


def test_accepting_twice_is_harmless(client, carer, invite):
    headers = login(client, carer)
    first = client.post(f"{CAREGIVERS}/{invite['id']}/accept", headers=headers).json()
    second = client.post(f"{CAREGIVERS}/{invite['id']}/accept", headers=headers)
    assert second.status_code == 200
    assert second.json()["accepted_at"] == first["accepted_at"]


def test_patient_cannot_accept_their_own_invite(client, auth_headers, invite):
    response = client.post(f"{CAREGIVERS}/{invite['id']}/accept", headers=auth_headers)
    assert response.status_code == 404
    assert response.json()["code"] == "LINK_NOT_FOUND"


def test_stranger_cannot_accept(client, db, invite):
    stranger = make_user(db, email="stranger@example.com", role=2)
    response = client.post(f"{CAREGIVERS}/{invite['id']}/accept", headers=login(client, stranger))
    assert response.status_code == 404


def test_unknown_link_cannot_be_accepted(client, auth_headers):
    assert client.post(f"{CAREGIVERS}/{uuid.uuid4()}/accept", headers=auth_headers).status_code == 404


def test_accept_requires_login(client):
    response = client.post(f"{CAREGIVERS}/{uuid.uuid4()}/accept")
    assert response.status_code == 401


def test_caregiver_declines_with_delete_and_patient_can_invite_again(client, db, auth_headers, carer, invite):
    response = client.delete(f"{CAREGIVERS}/{invite['id']}", headers=login(client, carer))
    assert response.status_code == 204
    assert db.get(Caregiver, uuid.UUID(invite["id"])) is None
    assert client.get(CAREGIVERS, headers=auth_headers).json() == []

    again = client.post(CAREGIVERS, json={"email": carer.email}, headers=auth_headers)
    assert again.status_code == 201
    assert again.json()["status"] == "pending"


def test_patient_cancels_pending_invite(client, auth_headers, carer, invite):
    assert client.delete(f"{CAREGIVERS}/{invite['id']}", headers=auth_headers).status_code == 204
    assert client.get(f"{CAREGIVERS}/invites", headers=login(client, carer)).json() == []


@pytest.mark.parametrize("who", ["caregiver declines", "patient withdraws"])
def test_an_ended_invite_leaves_no_notification(client, auth_headers, carer, invite, who):
    """It asked "Accept or decline", but there was nothing left to answer."""
    carer_headers = login(client, carer)
    by = carer_headers if who == "caregiver declines" else auth_headers
    assert client.delete(f"{CAREGIVERS}/{invite['id']}", headers=by).status_code == 204

    assert client.get("/api/v1/notifications", headers=carer_headers).json() == []
    assert client.get("/api/v1/notifications/unread-count", headers=carer_headers).json() == {"unread": 0}


def test_ending_an_accepted_link_removes_its_old_invite_only(client, auth_headers, carer, invite):
    carer_headers = login(client, carer)
    client.post(f"{CAREGIVERS}/{invite['id']}/accept", headers=carer_headers)
    assert client.delete(f"{CAREGIVERS}/{invite['id']}", headers=auth_headers).status_code == 204

    assert client.get("/api/v1/notifications", headers=carer_headers).json() == []
    kept = client.get("/api/v1/notifications", headers=auth_headers).json()
    assert [item["type"] for item in kept] == ["caregiver_accepted"]


def test_inviting_twice_conflicts_while_pending(client, auth_headers, carer, invite):
    response = client.post(CAREGIVERS, json={"email": carer.email}, headers=auth_headers)
    assert response.status_code == 409
    assert response.json()["code"] == "ALREADY_LINKED"


def test_pending_caregiver_gets_no_alerts(db, user, carer, invite):
    assert notification_service._caregivers_to_alert(db, {user.id})[user.id] == []
    link = db.get(Caregiver, uuid.UUID(invite["id"]))
    link.status = "accepted"
    db.commit()
    assert notification_service._caregivers_to_alert(db, {user.id})[user.id] == [carer.id]


def test_caregiver_can_turn_alerts_off_before_accepting(client, carer, invite):
    response = client.patch(
        f"{CAREGIVERS}/{invite['id']}", json={"notify_on_missed": False}, headers=login(client, carer)
    )
    assert response.status_code == 200
    assert response.json()["status"] == "pending"


def test_invite_notifications_text_without_names():
    assert notification_service.describe("caregiver_invite", None, None) == (
        "A patient asked you to be their caregiver. Accept or decline."
    )
    assert notification_service.describe("caregiver_accepted", None, None).startswith(
        "Your caregiver accepted"
    )


# ---------------------------------------------------------------- migration 0012

SERIAL_EMAILS = ("mig-patient@example.com", "mig-carer@example.com", "mig-other@example.com")


@pytest.fixture
def at_0011() -> Iterator[None]:
    cfg = alembic_config()
    command.downgrade(cfg, "0011")
    try:
        yield
    finally:
        command.upgrade(cfg, "head")
        with engine.begin() as connection:
            connection.execute(
                text("DELETE FROM users WHERE email = ANY(:emails)"), {"emails": list(SERIAL_EMAILS)}
            )


def _insert_user(connection, email: str):
    return connection.scalar(
        text(
            "INSERT INTO users (email, password_hash, full_name, role) VALUES (:email, 'x', 'M', 1) "
            "RETURNING id"
        ),
        {"email": email},
    )


def test_0012_keeps_existing_links_and_downgrade_drops_pending(at_0011) -> None:
    assert "status" not in {column["name"] for column in inspect(engine).get_columns("caregivers")}
    with engine.begin() as connection:
        patient, carer, other = (_insert_user(connection, email) for email in SERIAL_EMAILS)
        connection.execute(
            text("INSERT INTO caregivers (patient_id, caregiver_id) VALUES (:p, :c)"),
            {"p": patient, "c": carer},
        )

    cfg = alembic_config()
    command.upgrade(cfg, "0012")
    with engine.begin() as connection:
        assert (
            connection.scalar(text("SELECT status FROM caregivers WHERE patient_id = :p"), {"p": patient})
            == "accepted"
        )
        connection.execute(
            text("INSERT INTO caregivers (patient_id, caregiver_id, status) VALUES (:p, :c, 'pending')"),
            {"p": patient, "c": other},
        )
        connection.execute(
            text(
                "INSERT INTO notifications (id, user_id, type) "
                "VALUES ('caregiver_invite:mig', :u, 'caregiver_invite')"
            ),
            {"u": other},
        )

    command.downgrade(cfg, "0011")
    with engine.connect() as connection:
        rows = (
            connection.execute(
                text("SELECT caregiver_id FROM caregivers WHERE patient_id = :p"), {"p": patient}
            )
            .scalars()
            .all()
        )
        assert rows == [carer]
        assert (
            connection.scalar(text("SELECT count(*) FROM notifications WHERE id = 'caregiver_invite:mig'"))
            == 0
        )


def test_model_and_database_agree_on_status(db, user, carer):
    db.add(Caregiver(patient_id=user.id, caregiver_id=carer.id))
    db.commit()
    link = db.scalar(select(Caregiver).where(Caregiver.patient_id == user.id))
    db.refresh(link)
    assert link.status == "accepted"
