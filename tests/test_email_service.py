"""Brevo email sending, with httpx.MockTransport (no network)."""

import json
import logging

import httpx
import pytest

from app.config import settings
from app.services import email_service
from app.services.email_service import BREVO_SEND_URL, EmailDeliveryError, send_email

ARGS = ("rana@example.com", "Rana", "Your code", "Your code is 123456", "<p>Your code is 123456</p>")


@pytest.fixture
def brevo(monkeypatch):
    monkeypatch.setattr(settings, "brevo_api_key", "xkeysib-test-key")
    monkeypatch.setattr(settings, "email_from", "no-reply@medicue.test")
    monkeypatch.setattr(settings, "email_from_name", "MediCue")


def mock_client(status: int = 201, seen: list | None = None) -> httpx.Client:
    def handler(request: httpx.Request) -> httpx.Response:
        if seen is not None:
            seen.append(request)
        return httpx.Response(status, json={"messageId": "<1@brevo>"} if status < 300 else {"code": "x"})

    return httpx.Client(transport=httpx.MockTransport(handler))


def test_without_api_key_the_email_is_logged_not_sent(monkeypatch, caplog):
    monkeypatch.setattr(settings, "brevo_api_key", None)

    def no_network():
        raise AssertionError("must not create an HTTP client in dev mode")

    monkeypatch.setattr(email_service, "make_client", no_network)
    with caplog.at_level(logging.INFO, logger="app.services.email_service"):
        send_email(*ARGS)
    assert "NOT sent" in caplog.text
    assert "rana@example.com" in caplog.text and "Your code is 123456" in caplog.text


def test_request_shape(brevo, caplog):
    seen: list[httpx.Request] = []
    with caplog.at_level(logging.DEBUG):
        send_email(*ARGS, client=mock_client(201, seen))

    assert len(seen) == 1
    request = seen[0]
    assert request.method == "POST" and str(request.url) == BREVO_SEND_URL
    assert request.headers["api-key"] == "xkeysib-test-key"
    assert request.headers["accept"] == "application/json"
    assert request.headers["content-type"] == "application/json"
    assert json.loads(request.content) == {
        "sender": {"name": "MediCue", "email": "no-reply@medicue.test"},
        "to": [{"email": "rana@example.com", "name": "Rana"}],
        "subject": "Your code",
        "textContent": "Your code is 123456",
        "htmlContent": "<p>Your code is 123456</p>",
    }
    assert "123456" not in caplog.text and "xkeysib" not in caplog.text


@pytest.mark.parametrize("status", [400, 401, 500])
def test_non_2xx_raises(brevo, status):
    with pytest.raises(EmailDeliveryError, match=f"HTTP {status}"):
        send_email(*ARGS, client=mock_client(status))


def test_network_error_raises(brevo):
    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectTimeout("timed out", request=request)

    client = httpx.Client(transport=httpx.MockTransport(handler))
    with pytest.raises(EmailDeliveryError, match="Could not reach Brevo: ConnectTimeout"):
        send_email(*ARGS, client=client)


def test_missing_sender_raises(brevo, monkeypatch):
    monkeypatch.setattr(settings, "email_from", None)
    with pytest.raises(EmailDeliveryError, match="EMAIL_FROM"):
        send_email(*ARGS, client=mock_client())


def test_default_client_is_created_and_closed(brevo, monkeypatch):
    created: list[httpx.Client] = []

    def factory() -> httpx.Client:
        created.append(mock_client())
        return created[-1]

    monkeypatch.setattr(email_service, "make_client", factory)
    send_email(*ARGS)
    assert len(created) == 1 and created[0].is_closed


def test_passed_in_client_is_left_open(brevo):
    client = mock_client()
    send_email(*ARGS, client=client)
    assert not client.is_closed
    client.close()


def test_make_client_has_a_10_second_timeout():
    with email_service.make_client() as client:
        assert client.timeout == httpx.Timeout(10.0)
