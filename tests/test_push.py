"""Phone push notifications (docs/PUSH.md): phone registration, the push job and the FCM sender."""

import json
import logging
from collections.abc import Callable
from datetime import UTC, datetime, timedelta

import httpx
import jwt
import pytest
from alembic import command
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from sqlalchemy import func, inspect, select, text
from sqlalchemy.orm import Session

from app import jobs
from app.config import settings
from app.database import engine
from app.models import Caregiver, Notification, PushToken, User
from app.services import notification_service, push_sender, push_service
from app.services.push_sender import (
    FCM_SCOPE,
    GOOGLE_TOKEN_URL,
    FcmSender,
    LogSender,
    Outcome,
    PushConfigError,
    PushMessage,
)
from tests.conftest import PASSWORD, alembic_config, make_user

PHONE_A = "fcm-token-phone-a:" + "A" * 140
PHONE_B = "fcm-token-phone-b:" + "B" * 140
URL = "/api/v1/users/me/push-tokens"
NOW = datetime(2026, 12, 8, 18, 0, tzinfo=UTC)


class FakeSender:
    """Records each send; answers with the outcome set for that token (default SENT). An exception set
    for a token (or for all, via `error`) is raised instead."""

    def __init__(
        self, outcomes: dict[str, Outcome | Exception] | None = None, error: Exception | None = None
    ) -> None:
        self.outcomes = outcomes or {}
        self.error = error
        self.sent: list[tuple[str, PushMessage]] = []

    def send(self, token: str, message: PushMessage) -> Outcome:
        answer = self.error or self.outcomes.get(token, Outcome.SENT)
        if isinstance(answer, Exception):
            raise answer
        self.sent.append((token, message))
        return answer


@pytest.fixture(autouse=True)
def fresh_sender():
    push_sender.reset_sender()
    yield
    push_sender.reset_sender()


def tokens_of(db: Session, user: User) -> list[str]:
    return [token.token for token in push_service.user_tokens(db, user.id)]


def notify(
    db: Session, user: User, key: str = "dose_missed:1", type: str = "dose_missed", **extra
) -> Notification:
    extra.setdefault("medicine_name", "Glucophage")
    assert notification_service.create_notification(db, key=key, user_id=user.id, type=type, **extra)
    db.flush()
    return db.get(Notification, key)


# ---------------------------------------------------------------- phone registration (API)


def test_register_and_unregister_a_phone(client, db, user, auth_headers):
    response = client.post(URL, json={"token": PHONE_A, "platform": "android"}, headers=auth_headers)
    assert response.status_code == 204
    assert tokens_of(db, user) == [PHONE_A]

    # Registering again (every login) keeps one row and refreshes it.
    first_seen = db.scalar(select(PushToken.last_seen_at).where(PushToken.token == PHONE_A))
    assert (
        client.post(URL, json={"token": PHONE_A, "platform": "android"}, headers=auth_headers).status_code
        == 204
    )
    assert db.scalar(select(func.count()).select_from(PushToken)) == 1
    assert db.scalar(select(PushToken.last_seen_at).where(PushToken.token == PHONE_A)) >= first_seen

    assert client.delete(f"{URL}/{PHONE_A}", headers=auth_headers).status_code == 204
    assert tokens_of(db, user) == []
    # Logging out twice never fails.
    assert client.delete(f"{URL}/{PHONE_A}", headers=auth_headers).status_code == 204


@pytest.mark.parametrize(
    "body",
    [
        {"token": "short", "platform": "android"},
        {"token": "has spaces " + "x" * 30, "platform": "android"},
        {"token": PHONE_A, "platform": "blackberry"},
        {"token": PHONE_A},
    ],
)
def test_register_rejects_bad_input(client, auth_headers, body):
    assert client.post(URL, json=body, headers=auth_headers).status_code == 422


def test_unregister_rejects_a_malformed_token(client, auth_headers):
    assert client.delete(f"{URL}/bad%20token", headers=auth_headers).status_code == 422


def test_a_phone_moves_to_the_account_that_registered_it_last(db):
    rana, omar = make_user(db, "rana@example.com"), make_user(db, "omar@example.com")
    push_service.register_token(db, rana.id, PHONE_A, "android")
    push_service.register_token(db, omar.id, PHONE_A, "ios")
    assert tokens_of(db, rana) == []
    assert tokens_of(db, omar) == [PHONE_A]
    assert db.scalar(select(PushToken.platform).where(PushToken.token == PHONE_A)) == "ios"


def test_unregister_only_touches_your_own_phone(db):
    rana, omar = make_user(db, "rana@example.com"), make_user(db, "omar@example.com")
    push_service.register_token(db, rana.id, PHONE_A, "android")
    assert push_service.unregister_token(db, omar.id, PHONE_A) is False
    assert tokens_of(db, rana) == [PHONE_A]
    assert push_service.unregister_token(db, rana.id, PHONE_A) is True


def test_only_the_ten_most_recent_phones_are_kept(db, user):
    for number in range(12):
        push_service.register_token(
            db, user.id, f"phone-{number:02d}-" + "x" * 30, "android", NOW + timedelta(minutes=number)
        )
    kept = sorted(tokens_of(db, user))
    assert len(kept) == push_service.MAX_PHONES_PER_USER
    assert kept[0].startswith("phone-02-")  # the two oldest went


def test_deleting_the_account_deletes_its_phones(client, db, user, auth_headers):
    push_service.register_token(db, user.id, PHONE_A, "android")
    db.commit()
    assert client.delete("/api/v1/users/me", headers=auth_headers).status_code == 204
    assert db.scalar(select(func.count()).select_from(PushToken)) == 0


# ---------------------------------------------------------------- messages


def test_message_for_the_patient(db, user):
    when = datetime(2026, 12, 8, 9, 0, tzinfo=UTC)
    message = push_service.build_message(notify(db, user, slot_number=2, scheduled_at=when))
    assert message.title == "Missed dose"
    assert message.body == "You missed a dose. Open MediCue to see which medicine."
    assert message.data == {
        "notification_id": "dose_missed:1",
        "type": "dose_missed",
        "scheduled_at": when.isoformat(),
    }


def test_caregiver_message_names_neither_patient_nor_medicine(db):
    patient, caregiver = make_user(db, "rana@example.com"), make_user(db, "son@example.com")
    patient.full_name = "Rana Ali"
    notification = notify(
        db, caregiver, key="caregiver_missed:1:x", type="caregiver_missed", patient_id=patient.id
    )
    message = push_service.build_message(notification)
    assert message.title == "Missed dose"
    assert message.body == "One of your patients missed a dose. Open MediCue for details."
    # The app finds the patient from the data, which isn't shown on the lock screen.
    assert message.data["patient_id"] == str(patient.id)


@pytest.mark.parametrize("type_", sorted(push_service.TITLES))
@pytest.mark.parametrize("caregiver_copy", [False, True])
def test_no_push_text_names_the_medicine_or_patient(db, user, type_, caregiver_copy):
    """A push can show on a locked phone: its text must not reveal health details."""
    patient = make_user(db, "rana@example.com")
    patient.full_name = "Rana Ali"
    notification = notify(
        db,
        user,
        key=f"{type_}:privacy",
        type=type_,
        patient_id=patient.id if caregiver_copy else None,
        slot_number=2,
        details={"due_medicine_name": "Warfarin", "due_slot_number": 3},
    )
    message = push_service.build_message(notification)
    text = f"{message.title} {message.body}"
    for secret in ("Glucophage", "Warfarin", "Rana", "slot"):
        assert secret not in text
    assert "Open MediCue" in message.body or type_ == "device_offline"


@pytest.mark.parametrize("reason", ["strip_empty", "strip_last_pill"])
def test_strip_reminder_has_its_own_push_text(db, user, reason):
    details = {"reason": reason, "pills_seen": 0}
    message = push_service.build_message(
        notify(db, user, key="low_supply:strip:1", type="low_supply", slot_number=2, details=details)
    )
    assert message.title == "Check a strip"
    assert message.body == "A strip looks empty or almost empty. Open MediCue to see which slot."
    assert "Glucophage" not in str(message)
    assert message.data == {"notification_id": "low_supply:strip:1", "type": "low_supply"}


@pytest.mark.parametrize("details", [None, {"reason": "something_new"}])
def test_count_based_low_supply_keeps_its_push_text(db, user, details):
    message = push_service.build_message(
        notify(db, user, key="low_supply:1", type="low_supply", details=details)
    )
    assert (message.title, message.body) == ("Running low", push_service.BODIES["low_supply"])


def test_unknown_type_gets_generic_text(db, user):
    patient = make_user(db, "rana@example.com")
    notification = notify(db, user, key="device_offline:2", type="device_offline", medicine_name=None)
    notification.type = "something_new"
    assert push_service.build_message(notification).body == push_service.GENERIC_BODY
    notification.patient_id = patient.id
    assert push_service.build_message(notification).body == push_service.CAREGIVER_GENERIC_BODY


def test_unknown_type_gets_a_generic_title(db, user):
    notification = notify(db, user, key="device_offline:1", type="device_offline", medicine_name=None)
    notification.type = "something_new"
    assert push_service.build_message(notification).title == "MediCue"


# ---------------------------------------------------------------- the push job


def test_new_notifications_go_to_every_phone_once(db, user):
    push_service.register_token(db, user.id, PHONE_A, "android")
    push_service.register_token(db, user.id, PHONE_B, "ios")
    notification = notify(db, user)
    sender = FakeSender()

    counts = push_service.dispatch_pending(db, sender)
    assert counts == {"phone_sent": 2, "pushed": 1}
    assert sorted(token for token, _ in sender.sent) == sorted([PHONE_A, PHONE_B])
    assert notification.pushed_at is not None

    # The next run has nothing left to send.
    assert push_service.dispatch_pending(db, sender) == {}
    assert len(sender.sent) == 2


def test_a_notification_deleted_during_the_run_does_not_stop_the_others(db, user):
    push_service.register_token(db, user.id, PHONE_A, "android")
    notify(db, user, key="dose_missed:1")
    kept = notify(db, user, key="dose_missed:2")

    class Withdraws(FakeSender):
        def send(self, token, message):
            db.execute(text("DELETE FROM notifications WHERE id = 'dose_missed:1'"))
            return super().send(token, message)

    assert push_service.dispatch_pending(db, Withdraws()) == {"phone_sent": 2, "pushed": 2}
    db.expire_all()
    assert kept.pushed_at is not None and push_service.dispatch_pending(db, FakeSender()) == {}


def test_a_user_without_a_phone_is_marked_done(db, user):
    notification = notify(db, user)
    assert push_service.dispatch_pending(db, FakeSender()) == {"no_phone": 1}
    assert notification.pushed_at is not None


def test_an_already_read_notification_is_not_pushed(db, user):
    push_service.register_token(db, user.id, PHONE_A, "android")
    notification = notify(db, user, key="dose_unconfirmed:1", type="dose_unconfirmed")
    notification_service.mark_key_read(db, "dose_unconfirmed:1")
    db.refresh(notification)
    sender = FakeSender()
    assert push_service.dispatch_pending(db, sender) == {"already_read": 1}
    assert sender.sent == []


def test_old_notifications_stay_in_the_feed_only(db, user):
    push_service.register_token(db, user.id, PHONE_A, "android")
    notification = notify(db, user)
    later = notification.created_at + timedelta(minutes=settings.push_max_age_minutes + 1)
    sender = FakeSender()
    assert push_service.dispatch_pending(db, sender, later) == {"too_old": 1}
    assert sender.sent == []
    assert notification.pushed_at == later


def test_a_phone_firebase_no_longer_knows_is_removed(db, user):
    push_service.register_token(db, user.id, PHONE_A, "android")
    push_service.register_token(db, user.id, PHONE_B, "ios")
    notify(db, user, key="dose_missed:1")
    notify(db, user, key="dose_missed:2")
    sender = FakeSender({PHONE_A: Outcome.BAD_TOKEN})

    counts = push_service.dispatch_pending(db, sender)
    assert counts == {"phone_bad_token": 1, "phone_sent": 2, "pushed": 2}
    assert tokens_of(db, user) == [PHONE_B]
    # The removed phone isn't tried again for the second notification in the same run.
    assert [token for token, _ in sender.sent] == [PHONE_A, PHONE_B, PHONE_B]


def test_busy_firebase_means_try_again_next_run(db, user):
    push_service.register_token(db, user.id, PHONE_A, "android")
    notification = notify(db, user)
    assert push_service.dispatch_pending(db, FakeSender({PHONE_A: Outcome.RETRY})) == {
        "phone_retry": 1,
        "retry_later": 1,
    }
    assert notification.pushed_at is None

    assert push_service.dispatch_pending(db, FakeSender()) == {"phone_sent": 1, "pushed": 1}
    assert notification.pushed_at is not None


def test_one_refused_phone_does_not_block_the_notification(db, user):
    push_service.register_token(db, user.id, PHONE_A, "android")
    push_service.register_token(db, user.id, PHONE_B, "ios")
    notification = notify(db, user)
    counts = push_service.dispatch_pending(db, FakeSender({PHONE_A: Outcome.FAILED, PHONE_B: Outcome.RETRY}))
    assert counts == {"phone_failed": 1, "phone_retry": 1, "pushed": 1}
    assert notification.pushed_at is not None


def test_fcm_does_not_renew_its_token_when_apple_refuses():
    google = FakeGoogle([fcm_error(401, "UNAUTHENTICATED", "", "THIRD_PARTY_AUTH_ERROR")])
    assert fcm(google).send(PHONE_A, MESSAGE) is Outcome.FAILED
    assert len(google.token_requests) == 1 and len(google.send_requests) == 1


def test_a_strange_answer_from_google_means_retry():
    class OddGoogle(FakeGoogle):
        def __call__(self, request):
            if str(request.url) == GOOGLE_TOKEN_URL:
                return httpx.Response(200, json={"unexpected": True})
            return super().__call__(request)

    assert fcm(OddGoogle()).send(PHONE_A, MESSAGE) is Outcome.RETRY


def test_the_assertion_is_only_ever_posted_to_google():
    with pytest.raises(PushConfigError, match="token_uri"):
        FcmSender({**ACCOUNT, "token_uri": "https://attacker.example/token"})


def test_credentials_failing_after_one_phone_got_it_still_stamp_the_notification(db, user, caplog):
    push_service.register_token(db, user.id, PHONE_A, "android", NOW)
    push_service.register_token(db, user.id, PHONE_B, "ios", NOW + timedelta(seconds=1))
    first, second = notify(db, user, key="dose_missed:1"), notify(db, user, key="dose_missed:2")
    sender = FakeSender({PHONE_B: PushConfigError("refused")})
    with caplog.at_level(logging.ERROR):
        counts = push_service.dispatch_pending(db, sender)
    assert counts == {"phone_sent": 1, "config_error": 1, "pushed": 1}
    assert first.pushed_at is not None  # phone A has it: never sent again
    assert second.pushed_at is None  # waits for working credentials
    assert [token for token, _ in sender.sent] == [PHONE_A]


def test_a_surprise_error_on_one_phone_does_not_resend_the_others(db, user, caplog):
    push_service.register_token(db, user.id, PHONE_A, "android", NOW)
    push_service.register_token(db, user.id, PHONE_B, "ios", NOW + timedelta(seconds=1))
    notification = notify(db, user)
    with caplog.at_level(logging.ERROR):
        counts = push_service.dispatch_pending(db, FakeSender({PHONE_A: RuntimeError("bug")}))
    assert counts == {"phone_retry": 1, "phone_sent": 1, "pushed": 1}
    assert notification.pushed_at is not None
    assert "failed unexpectedly" in caplog.text


def test_a_run_stops_when_its_time_is_up(db, user):
    for number in range(3):
        notify(db, user, key=f"dose_missed:{number}")
    ticks = iter([0.0, 1.0, 2.0, settings.push_run_seconds + 1.0])
    counts = push_service.dispatch_pending(db, FakeSender(), clock=lambda: next(ticks))
    assert counts == {"no_phone": 2, "time_up": 1}
    assert push_service.dispatch_pending(db, FakeSender()) == {"no_phone": 1}


def test_no_caregiver_push_once_the_link_is_gone(db):
    patient, caregiver = make_user(db, "rana@example.com"), make_user(db, "son@example.com")
    push_service.register_token(db, caregiver.id, PHONE_B, "android")
    notification = notify(
        db, caregiver, key="caregiver_missed:9:x", type="caregiver_missed", patient_id=patient.id
    )
    sender = FakeSender()
    assert push_service.dispatch_pending(db, sender) == {"unlinked": 1}
    assert sender.sent == [] and notification.pushed_at is not None


def test_a_pending_caregiver_gets_only_the_invite(db):
    """Migration 0012: until the caregiver accepts, alerts about the patient are not pushed to them."""
    patient, caregiver = make_user(db, "nour@example.com"), make_user(db, "aunt@example.com")
    db.add(Caregiver(patient_id=patient.id, caregiver_id=caregiver.id, status="pending"))
    db.flush()
    push_service.register_token(db, caregiver.id, PHONE_B, "android")
    missed = notify(db, caregiver, key="caregiver_missed:7:x", type="caregiver_missed", patient_id=patient.id)
    invite = notify(
        db,
        caregiver,
        key="caregiver_invite:7",
        type="caregiver_invite",
        patient_id=patient.id,
        details={"patient_name": "Nour"},
    )
    sender = FakeSender()
    counts = push_service.dispatch_pending(db, sender)
    assert counts["unlinked"] == 1 and counts["pushed"] == 1
    assert missed.pushed_at is not None and invite.pushed_at is not None
    [(token, message)] = sender.sent
    assert token == PHONE_B
    assert message.title == "Caregiver invite"
    assert "Nour" not in message.body and "accept" in message.body


def test_caregiver_pushes_have_their_own_words():
    for type in ("caregiver_invite", "caregiver_accepted"):
        assert push_service.TITLES[type]
    assert "Nour" not in push_service.BODIES["caregiver_accepted"]


def test_phones_not_seen_for_a_login_lifetime_are_forgotten(db, user):
    push_service.register_token(
        db, user.id, PHONE_A, "android", NOW - timedelta(days=settings.refresh_token_expire_days + 1)
    )
    push_service.register_token(db, user.id, PHONE_B, "ios", NOW - timedelta(days=1))
    assert push_service.purge_stale_tokens(db, NOW) == 1
    assert tokens_of(db, user) == [PHONE_B]


def test_ending_all_sessions_forgets_the_phones(db, user):
    """Password reset or a stolen refresh token: a lost phone must stop showing alerts too."""
    from app.services import auth_service

    push_service.register_token(db, user.id, PHONE_A, "android")
    auth_service.revoke_all_sessions(db, user.id)
    assert tokens_of(db, user) == []


def test_bad_credentials_stop_the_run_and_keep_notifications_waiting(db, user, caplog):
    push_service.register_token(db, user.id, PHONE_A, "android")
    first, second = notify(db, user, key="dose_missed:1"), notify(db, user, key="dose_missed:2")
    with caplog.at_level(logging.ERROR):
        counts = push_service.dispatch_pending(db, FakeSender(error=PushConfigError("refused")))
    assert counts == {"config_error": 1}
    assert first.pushed_at is None and second.pushed_at is None
    assert "fix the Firebase settings" in caplog.text


def test_batch_size_is_respected(db, user, monkeypatch):
    monkeypatch.setattr(settings, "push_batch_size", 2)
    for number in range(3):
        notify(db, user, key=f"dose_missed:{number}")
    assert push_service.dispatch_pending(db, FakeSender()) == {"no_phone": 2}
    assert push_service.dispatch_pending(db, FakeSender()) == {"no_phone": 1}


def test_missed_dose_reaches_the_caregivers_phone(db):
    patient, caregiver = make_user(db, "rana@example.com"), make_user(db, "son@example.com")
    patient.full_name = "Rana Ali"
    from tests.factories import make_link

    make_link(db, patient, caregiver)
    push_service.register_token(db, caregiver.id, PHONE_B, "android")
    notify(db, caregiver, key="caregiver_missed:9:x", type="caregiver_missed", patient_id=patient.id)
    sender = FakeSender()
    push_service.dispatch_pending(db, sender)
    [(token, message)] = sender.sent
    assert token == PHONE_B
    assert message.body == "One of your patients missed a dose. Open MediCue for details."


@pytest.fixture
def factory(db: Session, monkeypatch: pytest.MonkeyPatch) -> Callable[[], Session]:
    monkeypatch.setattr(db, "close", lambda: None)
    return lambda: db


def test_job_uses_the_configured_sender(db, user, factory, monkeypatch, caplog):
    monkeypatch.setattr(settings, "push_provider", "log")
    push_service.register_token(db, user.id, PHONE_A, "android")
    notify(db, user)
    with caplog.at_level(logging.INFO, logger="app.services.push_sender"):
        assert jobs.push_notifications_job(factory) == {"phone_sent": 1, "pushed": 1}
    assert "NOT sent" in caplog.text and "type=dose_missed notification=dose_missed:1" in caplog.text
    assert "Glucophage" not in caplog.text  # no medicine or patient names in server logs
    assert PHONE_A not in caplog.text  # only the last characters of a token are logged


def test_job_reports_missing_credentials(factory, monkeypatch, caplog):
    monkeypatch.setattr(settings, "push_provider", "fcm")
    monkeypatch.setattr(settings, "fcm_service_account_file", None)
    monkeypatch.setattr(settings, "fcm_service_account_json", None)
    with caplog.at_level(logging.ERROR):
        assert jobs.push_notifications_job(factory) == {"config_error": 1}
    assert "fix the Firebase settings" in caplog.text


def test_job_is_registered_every_five_seconds():
    [spec] = [job for job in jobs.JOBS if job.id == jobs.PUSH_NOTIFICATIONS]
    assert spec.func is jobs.push_notifications_job
    assert spec.interval == timedelta(seconds=5)


# ---------------------------------------------------------------- test push (API)


def test_push_test_endpoint(client, db, user, auth_headers, monkeypatch):
    monkeypatch.setattr(settings, "push_provider", "log")
    push_service.register_token(db, user.id, PHONE_A, "android")
    db.commit()
    response = client.post("/api/v1/users/me/push-test", headers=auth_headers)
    assert response.status_code == 200
    assert response.json() == {"phones": 1, "sent": 1, "removed": 0, "failed": 0}
    assert db.scalar(select(func.count()).select_from(Notification)) == 0  # nothing added to the feed


def test_push_test_reports_removed_and_failed_phones(db, user):
    push_service.register_token(db, user.id, PHONE_A, "android")
    push_service.register_token(db, user.id, PHONE_B, "ios")
    result = push_service.send_test(
        db, user, FakeSender({PHONE_A: Outcome.BAD_TOKEN, PHONE_B: Outcome.RETRY})
    )
    assert result == {"phones": 2, "sent": 0, "removed": 1, "failed": 1}
    assert tokens_of(db, user) == [PHONE_B]


def test_push_test_without_firebase_setup_is_503(client, auth_headers, monkeypatch):
    monkeypatch.setattr(settings, "push_provider", "fcm")
    monkeypatch.setattr(settings, "fcm_service_account_file", None)
    monkeypatch.setattr(settings, "fcm_service_account_json", None)
    response = client.post("/api/v1/users/me/push-test", headers=auth_headers)
    assert response.status_code == 503
    assert response.json()["code"] == "PUSH_NOT_CONFIGURED"


# ---------------------------------------------------------------- FCM sender (no network)

PRIVATE_KEY = rsa.generate_private_key(public_exponent=65537, key_size=2048)
PRIVATE_PEM = PRIVATE_KEY.private_bytes(
    serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()
).decode()
ACCOUNT = {
    "type": "service_account",
    "project_id": "medicue-test",
    "private_key_id": "key-1",
    "private_key": PRIVATE_PEM,
    "client_email": "push@medicue-test.iam.gserviceaccount.com",
    "token_uri": GOOGLE_TOKEN_URL,
}
SEND_URL = "https://fcm.googleapis.com/v1/projects/medicue-test/messages:send"
MESSAGE = PushMessage(title="Missed dose", body="You missed Glucophage.", data={"type": "dose_missed"})


class FakeGoogle:
    """httpx transport playing Google's token endpoint and FCM."""

    def __init__(self, send_responses: list[httpx.Response] | None = None, token_status: int = 200) -> None:
        self.send_responses = list(send_responses or [])
        self.token_status = token_status
        self.token_requests: list[httpx.Request] = []
        self.send_requests: list[httpx.Request] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        if str(request.url) == GOOGLE_TOKEN_URL:
            self.token_requests.append(request)
            if self.token_status != 200:
                return httpx.Response(self.token_status, json={"error": "invalid_grant"})
            return httpx.Response(
                200, json={"access_token": f"access-{len(self.token_requests)}", "expires_in": 3600}
            )
        assert str(request.url) == SEND_URL
        self.send_requests.append(request)
        if self.send_responses:
            return self.send_responses.pop(0)
        return httpx.Response(200, json={"name": "projects/medicue-test/messages/1"})


def fcm(google: FakeGoogle, clock: Callable[[], float] = lambda: 1_800_000_000.0) -> FcmSender:
    return FcmSender(ACCOUNT, client=httpx.Client(transport=httpx.MockTransport(google)), clock=clock)


def fcm_error(status: int, error_status: str, message: str = "", code: str | None = None) -> httpx.Response:
    details = (
        [{"@type": "type.googleapis.com/google.firebase.fcm.v1.FcmError", "errorCode": code}] if code else []
    )
    return httpx.Response(
        status,
        json={"error": {"code": status, "status": error_status, "message": message, "details": details}},
    )


def test_fcm_request_shape():
    google = FakeGoogle()
    assert fcm(google).send(PHONE_A, MESSAGE) is Outcome.SENT

    [token_request] = google.token_requests
    form = dict(httpx.QueryParams(token_request.content.decode()))
    assert form["grant_type"] == "urn:ietf:params:oauth:grant-type:jwt-bearer"
    claims = jwt.decode(
        form["assertion"],
        PRIVATE_KEY.public_key(),
        algorithms=["RS256"],
        audience=GOOGLE_TOKEN_URL,
        options={"verify_iat": False, "verify_exp": False},  # the test clock is fixed
    )
    assert claims["iss"] == ACCOUNT["client_email"]
    assert claims["scope"] == FCM_SCOPE
    assert claims["exp"] - claims["iat"] == 3600
    assert jwt.get_unverified_header(form["assertion"])["kid"] == "key-1"

    [send_request] = google.send_requests
    assert send_request.headers["authorization"] == "Bearer access-1"
    assert json.loads(send_request.content) == {
        "message": {
            "token": PHONE_A,
            "notification": {"title": "Missed dose", "body": "You missed Glucophage."},
            "data": {"type": "dose_missed"},
            "android": {
                "priority": "high",
                "notification": {"channel_id": "medicue_alerts", "visibility": "PRIVATE"},
            },
            "apns": {"headers": {"apns-priority": "10"}, "payload": {"aps": {"sound": "default"}}},
        }
    }


def test_fcm_reuses_the_access_token_until_it_nearly_expires():
    now = [1_800_000_000.0]
    google = FakeGoogle()
    sender = fcm(google, clock=lambda: now[0])
    sender.send(PHONE_A, MESSAGE)
    now[0] += 3000
    sender.send(PHONE_A, MESSAGE)
    assert len(google.token_requests) == 1
    now[0] += 560  # within a minute of expiry
    sender.send(PHONE_A, MESSAGE)
    assert len(google.token_requests) == 2
    assert google.send_requests[-1].headers["authorization"] == "Bearer access-2"


def test_fcm_renews_a_rejected_access_token_once():
    google = FakeGoogle([fcm_error(401, "UNAUTHENTICATED")])
    assert fcm(google).send(PHONE_A, MESSAGE) is Outcome.SENT
    assert len(google.token_requests) == 2
    assert [r.headers["authorization"] for r in google.send_requests] == [
        "Bearer access-1",
        "Bearer access-2",
    ]


@pytest.mark.parametrize(
    ("response", "outcome"),
    [
        (fcm_error(404, "NOT_FOUND", "Requested entity was not found.", "UNREGISTERED"), Outcome.BAD_TOKEN),
        # Not deleted: a service account from the wrong project would otherwise wipe every phone.
        (fcm_error(403, "PERMISSION_DENIED", "SenderId mismatch", "SENDER_ID_MISMATCH"), Outcome.FAILED),
        # Apple refused (no APNs key yet): only that iPhone fails, the run goes on.
        (fcm_error(401, "UNAUTHENTICATED", "Auth error from APNS", "THIRD_PARTY_AUTH_ERROR"), Outcome.FAILED),
        # A 404 that isn't FCM saying "unknown token" (wrong URL, proxy) must not delete phones.
        (httpx.Response(404, text="<html>Not found</html>"), Outcome.FAILED),
        (httpx.Response(400, json={"error": "just a string"}), Outcome.FAILED),
        (httpx.Response(400, json=["not", "an", "object"]), Outcome.FAILED),
        (
            fcm_error(
                400, "INVALID_ARGUMENT", "The registration token is not a valid FCM registration token"
            ),
            Outcome.BAD_TOKEN,
        ),
        (
            fcm_error(400, "INVALID_ARGUMENT", "Invalid value at 'message.data'", "INVALID_ARGUMENT"),
            Outcome.FAILED,
        ),
        (fcm_error(429, "RESOURCE_EXHAUSTED", "", "QUOTA_EXCEEDED"), Outcome.RETRY),
        (fcm_error(503, "UNAVAILABLE", "", "UNAVAILABLE"), Outcome.RETRY),
        (fcm_error(500, "INTERNAL", "", "INTERNAL"), Outcome.RETRY),
        (httpx.Response(502, text="<html>Bad gateway</html>"), Outcome.RETRY),
        (httpx.Response(400, text="not json"), Outcome.FAILED),
    ],
)
def test_fcm_error_handling(response, outcome):
    assert fcm(FakeGoogle([response])).send(PHONE_A, MESSAGE) is outcome


def test_fcm_permission_problem_is_a_config_error():
    with pytest.raises(PushConfigError):
        fcm(FakeGoogle([fcm_error(403, "PERMISSION_DENIED", "API not enabled")])).send(PHONE_A, MESSAGE)


def test_fcm_unreachable_means_retry():
    def offline(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("no route", request=request)

    sender = FcmSender(ACCOUNT, client=httpx.Client(transport=httpx.MockTransport(offline)))
    assert sender.send(PHONE_A, MESSAGE) is Outcome.RETRY


def test_google_busy_means_retry_and_refusal_is_a_config_error():
    assert fcm(FakeGoogle(token_status=503)).send(PHONE_A, MESSAGE) is Outcome.RETRY
    with pytest.raises(PushConfigError, match="refused the Firebase service account"):
        fcm(FakeGoogle(token_status=400)).send(PHONE_A, MESSAGE)


def test_service_account_must_be_complete_and_readable():
    with pytest.raises(PushConfigError, match="private_key"):
        FcmSender({**ACCOUNT, "private_key": ""})
    broken = FcmSender(
        {**ACCOUNT, "private_key": "-----BEGIN PRIVATE KEY-----\nnope\n-----END PRIVATE KEY-----"}
    )
    with pytest.raises(PushConfigError, match="could not be read"):
        broken.send(PHONE_A, MESSAGE)
    without_kid = {key: value for key, value in ACCOUNT.items() if key not in ("private_key_id", "token_uri")}
    google = FakeGoogle()
    FcmSender(without_kid, client=httpx.Client(transport=httpx.MockTransport(google))).send(PHONE_A, MESSAGE)
    assert "kid" not in jwt.get_unverified_header(
        dict(httpx.QueryParams(google.token_requests[0].content.decode()))["assertion"]
    )


def test_load_service_account(monkeypatch, tmp_path):
    monkeypatch.setattr(settings, "fcm_service_account_json", json.dumps(ACCOUNT))
    assert push_sender.load_service_account()["project_id"] == "medicue-test"

    monkeypatch.setattr(settings, "fcm_service_account_json", None)
    path = tmp_path / "firebase.json"
    path.write_text(json.dumps(ACCOUNT), encoding="utf-8")
    monkeypatch.setattr(settings, "fcm_service_account_file", path)
    assert push_sender.load_service_account()["client_email"] == ACCOUNT["client_email"]

    path.write_text("{not json", encoding="utf-8")
    with pytest.raises(PushConfigError, match="could not be read"):
        push_sender.load_service_account()
    monkeypatch.setattr(settings, "fcm_service_account_file", tmp_path / "missing.json")
    with pytest.raises(PushConfigError, match="could not be read"):
        push_sender.load_service_account()


def test_make_sender_and_cache(monkeypatch):
    monkeypatch.setattr(settings, "push_provider", "log")
    assert isinstance(push_sender.make_sender(), LogSender)
    first = push_sender.get_sender()
    assert push_sender.get_sender() is first

    monkeypatch.setattr(settings, "push_provider", "fcm")
    monkeypatch.setattr(settings, "fcm_service_account_json", json.dumps(ACCOUNT))
    push_sender.reset_sender()
    sender = push_sender.get_sender()
    assert isinstance(sender, FcmSender)
    push_sender.reset_sender()  # closes its HTTP client
    assert sender._http.is_closed


# ---------------------------------------------------------------- migration 0008


def test_0008_marks_existing_notifications_pushed_and_downgrades():
    cfg = alembic_config()
    command.downgrade(cfg, "0007")
    try:
        assert "push_tokens" not in inspect(engine).get_table_names()
        with engine.begin() as connection:
            user_id = connection.scalar(
                text(
                    "INSERT INTO users (email, password_hash, full_name) "
                    "VALUES ('migration-push@example.com', 'x', 'M') RETURNING id"
                )
            )
            connection.execute(
                text(
                    "INSERT INTO notifications (id, user_id, type) "
                    "VALUES ('dose_missed:mig', :user, 'dose_missed')"
                ),
                {"user": user_id},
            )
        command.upgrade(cfg, "0008")
        with engine.connect() as connection:
            pushed_at, created_at = connection.execute(
                text("SELECT pushed_at, created_at FROM notifications WHERE id = 'dose_missed:mig'")
            ).one()
        assert pushed_at == created_at  # old alerts are never pushed
        assert "push_tokens" in inspect(engine).get_table_names()
        command.downgrade(cfg, "0007")
        assert "pushed_at" not in {c["name"] for c in inspect(engine).get_columns("notifications")}
    finally:
        command.upgrade(cfg, "head")
        with engine.begin() as connection:
            connection.execute(text("DELETE FROM users WHERE email = 'migration-push@example.com'"))


# ---------------------------------------------------------------- rate limits


@pytest.fixture
def rate_limits_on():
    from app.core.rate_limit import limiter

    limiter.reset()
    limiter.enabled = True
    yield
    limiter.enabled = False
    limiter.reset()


def test_push_test_is_limited_per_account_not_per_ip(
    rate_limits_on, client, db, user, auth_headers, monkeypatch
):
    monkeypatch.setattr(settings, "push_provider", "log")
    codes = [client.post("/api/v1/users/me/push-test", headers=auth_headers).status_code for _ in range(6)]
    assert codes == [200] * 5 + [429]
    # Same IP (the test client), another account: its own budget.
    other = make_user(db, "omar@example.com")
    db.commit()
    login = client.post("/api/v1/auth/login", json={"email": other.email, "password": PASSWORD})
    other_headers = {"Authorization": f"Bearer {login.json()['access_token']}"}
    assert client.post("/api/v1/users/me/push-test", headers=other_headers).status_code == 200


def test_phone_registration_is_rate_limited(rate_limits_on, client, auth_headers):
    body = {"token": PHONE_A, "platform": "android"}
    codes = [client.post(URL, json=body, headers=auth_headers).status_code for _ in range(31)]
    assert codes == [204] * 30 + [429]


def test_rate_limit_key_without_a_valid_token_is_the_ip():
    from starlette.requests import Request

    from app.core.rate_limit import user_key

    def request(headers):
        return Request({"type": "http", "headers": headers, "client": ("1.2.3.4", 0)})

    assert user_key(request([(b"authorization", b"Bearer not-a-jwt")])) == "1.2.3.4"
    assert user_key(request([])) == "1.2.3.4"


def test_push_test_stops_on_bad_credentials(db, user):
    push_service.register_token(db, user.id, PHONE_A, "android")
    with pytest.raises(PushConfigError):
        push_service.send_test(db, user, FakeSender(error=PushConfigError("refused")))
