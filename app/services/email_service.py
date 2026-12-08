"""Transactional email through Brevo's HTTP API (https://developers.brevo.com/reference/sendtransacemail).

Without BREVO_API_KEY nothing is sent: the whole email is written to the log at INFO instead, so
"Forgot password" can be tried locally without an account. With a key set, the message body
(which may hold a reset code) is never logged.
"""

import logging

import httpx

from app.config import settings

logger = logging.getLogger(__name__)

BREVO_SEND_URL = "https://api.brevo.com/v3/smtp/email"
TIMEOUT_SECONDS = 10.0


class EmailDeliveryError(Exception):
    """The email could not be handed to Brevo (bad configuration, network error or a non-2xx answer)."""


def make_client() -> httpx.Client:
    """The HTTP client used when none is passed in. Tests replace it with one on httpx.MockTransport."""
    return httpx.Client(timeout=TIMEOUT_SECONDS)


def send_email(
    to_email: str,
    to_name: str,
    subject: str,
    text: str,
    html: str,
    *,
    client: httpx.Client | None = None,
) -> None:
    """Send one email, or log it when no Brevo API key is configured. Raises EmailDeliveryError."""
    if not settings.brevo_api_key:
        logger.info(
            "BREVO_API_KEY is not set, so this email was NOT sent.\nTo: %s <%s>\nSubject: %s\n\n%s",
            to_name,
            to_email,
            subject,
            text,
        )
        return
    if not settings.email_from:
        raise EmailDeliveryError("EMAIL_FROM is not set. Use a sender address verified in Brevo.")

    payload = {
        "sender": {"name": settings.email_from_name, "email": settings.email_from},
        "to": [{"email": to_email, "name": to_name}],
        "subject": subject,
        "textContent": text,
        "htmlContent": html,
    }
    headers = {
        "api-key": settings.brevo_api_key,
        "accept": "application/json",
        "content-type": "application/json",
    }
    http = client or make_client()
    try:
        response = http.post(BREVO_SEND_URL, json=payload, headers=headers, timeout=TIMEOUT_SECONDS)
    except httpx.HTTPError as exc:
        raise EmailDeliveryError(f"Could not reach Brevo: {exc.__class__.__name__}") from exc
    finally:
        if client is None:
            http.close()
    if not response.is_success:
        raise EmailDeliveryError(
            f"Brevo refused the email: HTTP {response.status_code} {response.text[:300]}"
        )
    logger.info("email %r handed to Brevo (HTTP %s)", subject, response.status_code)
