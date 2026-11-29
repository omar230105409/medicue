"""Forgot password / reset password (POST /auth/forgot-password, POST /auth/reset-password)."""

import json
import logging
import re
from datetime import timedelta

import httpx
import pytest
import time_machine
from sqlalchemy import select

from app.config import settings
from app.models import PasswordResetCode, RefreshToken, User
from app.services import email_service, password_reset_service
from app.services.password_reset_service import hash_code
from tests.conftest import PASSWORD, make_user

FORGOT = "/api/v1/auth/forgot-password"
RESET = "/api/v1/auth/reset-password"
LOGIN = "/api/v1/auth/login"
REFRESH = "/api/v1/auth/refresh"
NEW_PASSWORD = "brand-new-secret-77"


@pytest.fixture
def outbox(monkeypatch) -> list[dict]:
    """Capture emails instead of sending them."""
    sent: list[dict] = []

    def fake_send(to_email, to_name, subject, text, html, **_):
        sent.append({"to": to_email, "name": to_name, "subject": subject, "text": text, "html": html})

    monkeypatch.setattr(email_service, "send_email", fake_send)
    return sent


def code_from(mail: dict) -> str:
    return re.search(r"\b(\d{6})\b", mail["text"]).group(1)


def ask_code(client, outbox, email: str) -> str:
    response = client.post(FORGOT, json={"email": email})
    assert response.status_code == 202, response.text
    return code_from(outbox[-1])


def reset(client, email: str, code: str, password: str = NEW_PASSWORD):
    return client.post(RESET, json={"email": email, "code": code, "new_password": password})


def assert_invalid(response):
    assert response.status_code == 400, response.text
    assert response.json() == {
        "detail": password_reset_service.INVALID_CODE_MESSAGE,
        "code": "INVALID_RESET_CODE",
    }


def other_code(code: str) -> str:
    return f"{(int(code) + 1) % 1_000_000:06d}"


# --- forgot-password ------------------------------------------------------------------


def test_forgot_password_unknown_email_looks_the_same_and_sends_nothing(client, db, outbox):
    response = client.post(FORGOT, json={"email": "nobody@example.com"})
    assert response.status_code == 202
    assert response.json() == {"message": password_reset_service.FORGOT_PASSWORD_MESSAGE}
    assert outbox == []
    assert db.scalars(select(PasswordResetCode)).all() == []


def test_forgot_password_emails_a_code_and_stores_only_its_hash(frozen_now, client, db, user, outbox):
    response = client.post(FORGOT, json={"email": user.email.upper()})  # email is case-insensitive
    assert response.status_code == 202
    assert response.json() == {"message": password_reset_service.FORGOT_PASSWORD_MESSAGE}

    assert len(outbox) == 1
    mail = outbox[0]
    code = code_from(mail)
    assert mail["to"] == user.email and mail["name"] == user.full_name
    assert mail["subject"] == "Your MediCue password reset code"
    assert "15 minutes" in mail["text"] and "ignore this email" in mail["text"]
    assert code in mail["html"] and "15 minutes" in mail["html"]

    row = db.scalar(select(PasswordResetCode).where(PasswordResetCode.user_id == user.id))
    assert row.code_hash == hash_code(code) and code not in row.code_hash
    assert row.expires_at == frozen_now + timedelta(minutes=15)
    assert row.used_at is None and row.failed_attempts == 0


def test_reset_email_escapes_the_name_in_html():
    user = User(email="html@example.com", full_name="<b>Eve</b>")
    mail = password_reset_service.build_reset_email(user, "123456")
    assert "&lt;b&gt;Eve&lt;/b&gt;" in mail.html and "<b>Eve</b>" not in mail.html
    assert "123456" in mail.text


def test_generated_codes_are_six_digits():
    codes = {password_reset_service.generate_code() for _ in range(50)}
    assert all(re.fullmatch(r"\d{6}", c) for c in codes)
    assert len(codes) > 1


def test_at_most_three_codes_per_hour(frozen_now, client, db, user, outbox):
    statuses = [client.post(FORGOT, json={"email": user.email}).status_code for _ in range(4)]
    assert statuses == [202] * 4
    assert len(outbox) == 3  # the fourth answer looks the same but sends nothing
    assert len(db.scalars(select(PasswordResetCode)).all()) == 3

    with time_machine.travel(frozen_now + timedelta(hours=1, minutes=1), tick=False):
        assert client.post(FORGOT, json={"email": user.email}).status_code == 202
    assert len(outbox) == 4


def test_email_failure_still_answers_202_and_is_logged(client, user, monkeypatch, caplog):
    def broken(*_, **__):
        raise email_service.EmailDeliveryError("Brevo refused the email: HTTP 401")

    monkeypatch.setattr(email_service, "send_email", broken)
    with caplog.at_level(logging.ERROR, logger="app.services.password_reset_service"):
        response = client.post(FORGOT, json={"email": user.email})
    assert response.status_code == 202
    assert response.json() == {"message": password_reset_service.FORGOT_PASSWORD_MESSAGE}
    assert "could not be sent" in caplog.text


def test_dev_mode_without_brevo_key_logs_the_email(client, user, monkeypatch, caplog):
    monkeypatch.setattr(settings, "brevo_api_key", None)
    with caplog.at_level(logging.INFO, logger="app.services.email_service"):
        assert client.post(FORGOT, json={"email": user.email}).status_code == 202
    assert "NOT sent" in caplog.text and user.email in caplog.text
    code = re.search(r"reset code is: (\d{6})", caplog.text).group(1)
    assert reset(client, user.email, code).status_code == 204


def test_with_brevo_key_the_email_goes_to_brevo(client, user, monkeypatch, caplog):
    requests: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return httpx.Response(201, json={"messageId": "<x@smtp-relay.mailin.fr>"})

    monkeypatch.setattr(settings, "brevo_api_key", "xkeysib-test")
    monkeypatch.setattr(settings, "email_from", "no-reply@medicue.test")
    monkeypatch.setattr(
        email_service, "make_client", lambda: httpx.Client(transport=httpx.MockTransport(handler))
    )
    with caplog.at_level(logging.DEBUG):
        assert client.post(FORGOT, json={"email": user.email}).status_code == 202

    assert len(requests) == 1
    body = json.loads(requests[0].content)
    assert body["to"] == [{"email": user.email, "name": user.full_name}]
    code = re.search(r"reset code is: (\d{6})", body["textContent"]).group(1)
    assert code not in caplog.text  # never log codes once a real key is set
    assert reset(client, user.email, code).status_code == 204


# --- reset-password -------------------------------------------------------------------


def test_reset_password_success(client, db, user, tokens, outbox):
    code = ask_code(client, outbox, user.email)
    response = reset(client, user.email.upper(), f" {code} ")  # spaces around a pasted code are fine
    assert response.status_code == 204
    assert response.content == b""

    row = db.scalar(select(PasswordResetCode).where(PasswordResetCode.user_id == user.id))
    assert row.used_at is not None

    # logged out everywhere: every refresh token is revoked
    live = db.scalars(
        select(RefreshToken).where(RefreshToken.user_id == user.id, RefreshToken.revoked_at.is_(None))
    ).all()
    assert live == []
    assert client.post(REFRESH, json={"refresh_token": tokens["refresh_token"]}).status_code == 401

    # the new password works, the old one does not
    assert client.post(LOGIN, json={"email": user.email, "password": PASSWORD}).status_code == 401
    assert client.post(LOGIN, json={"email": user.email, "password": NEW_PASSWORD}).status_code == 200


def test_a_code_works_only_once(client, user, outbox):
    code = ask_code(client, outbox, user.email)
    assert reset(client, user.email, code).status_code == 204
    assert_invalid(reset(client, user.email, code, password="yet-another-pass-1"))


def test_code_expires_after_15_minutes(frozen_now, client, user, outbox):
    code = ask_code(client, outbox, user.email)
    with time_machine.travel(frozen_now + timedelta(minutes=15), tick=False):
        assert_invalid(reset(client, user.email, code))


def test_code_still_works_just_before_expiry(frozen_now, client, user, outbox):
    code = ask_code(client, outbox, user.email)
    with time_machine.travel(frozen_now + timedelta(minutes=14, seconds=59), tick=False):
        assert reset(client, user.email, code).status_code == 204


def test_new_code_invalidates_the_earlier_one(frozen_now, client, user, outbox):
    first = ask_code(client, outbox, user.email)
    with time_machine.travel(frozen_now + timedelta(minutes=1), tick=False):
        second = ask_code(client, outbox, user.email)
        if first != second:  # 1 in a million they are equal
            assert_invalid(reset(client, user.email, first))
        assert reset(client, user.email, second).status_code == 204


def test_wrong_guesses_burn_the_code(client, db, user, outbox):
    code = ask_code(client, outbox, user.email)
    wrong = other_code(code)
    for _ in range(settings.password_reset_max_attempts):
        assert_invalid(reset(client, user.email, wrong))
    row = db.scalar(select(PasswordResetCode).where(PasswordResetCode.user_id == user.id))
    assert row.failed_attempts == settings.password_reset_max_attempts
    assert_invalid(reset(client, user.email, code))  # even the right code is dead now


def test_a_few_wrong_guesses_are_counted_but_allowed(client, db, user, outbox):
    code = ask_code(client, outbox, user.email)
    for _ in range(settings.password_reset_max_attempts - 1):
        assert_invalid(reset(client, user.email, other_code(code)))
    row = db.scalar(select(PasswordResetCode).where(PasswordResetCode.user_id == user.id))
    assert row.failed_attempts == settings.password_reset_max_attempts - 1
    assert reset(client, user.email, code).status_code == 204


def test_unknown_email_and_no_code_give_the_same_answer(client, user, outbox):
    assert_invalid(reset(client, "nobody@example.com", "123456"))
    assert_invalid(reset(client, user.email, "123456"))  # never asked for a code


def test_codes_belong_to_one_account(client, db, user, outbox):
    other = make_user(db, email="other@example.com")
    code = ask_code(client, outbox, user.email)
    assert_invalid(reset(client, other.email, code))


def test_new_password_follows_the_registration_rules(client, user, outbox):
    code = ask_code(client, outbox, user.email)
    response = reset(client, user.email, code, password="short")
    assert response.status_code == 422
    assert response.json()["code"] == "VALIDATION_ERROR"
    response = reset(client, user.email, code, password="ب" * 40)  # 80 bytes > bcrypt's 72
    assert response.status_code == 422
    assert reset(client, user.email, code).status_code == 204  # failed validation did not burn it
