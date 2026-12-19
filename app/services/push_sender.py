"""Sending one push message to one phone (docs/PUSH.md).

Two senders share one interface:

* `LogSender` (PUSH_PROVIDER=log, the default): nothing leaves the server; each push is logged (type and id
  only), so the whole flow can be tried without a Firebase project.
* `FcmSender` (PUSH_PROVIDER=fcm): Firebase Cloud Messaging HTTP v1
  (https://firebase.google.com/docs/reference/fcm/rest/v1/projects.messages/send). It signs a short JWT
  with the Firebase service account, swaps it for an OAuth access token (cached ~1 h) and posts the
  message. Error handling follows https://firebase.google.com/docs/cloud-messaging/error-codes.

`send` never raises for a problem with one phone; it returns an `Outcome`. A problem with our own
credentials raises `PushConfigError`, because every other send would fail the same way.
"""

import enum
import json
import logging
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Protocol

import httpx
import jwt

from app.config import settings

logger = logging.getLogger(__name__)

FCM_SCOPE = "https://www.googleapis.com/auth/firebase.messaging"
FCM_SEND_URL = "https://fcm.googleapis.com/v1/projects/{project_id}/messages:send"
GOOGLE_TOKEN_URL = "https://oauth2.googleapis.com/token"
JWT_BEARER_GRANT = "urn:ietf:params:oauth:grant-type:jwt-bearer"
TIMEOUT_SECONDS = 10.0
ACCESS_TOKEN_MARGIN_SECONDS = 60  # renew this long before Google's expiry
ANDROID_CHANNEL_ID = "medicue_alerts"  # the Flutter app creates this channel (docs/PUSH.md)
RETRY_STATUSES = {429, 500, 502, 503, 504}
DEAD_TOKEN_CODES = {"UNREGISTERED"}  # the app was uninstalled or the token rotated
THIRD_PARTY_AUTH_ERROR = "THIRD_PARTY_AUTH_ERROR"  # Apple (APNs) refused: no APNs key in Firebase


class Outcome(enum.StrEnum):
    SENT = "sent"
    BAD_TOKEN = "bad_token"  # the phone is gone or the token is not ours: delete it
    RETRY = "retry"  # FCM busy or unreachable: try again on the next run
    FAILED = "failed"  # refused for another reason: give up on this message for this phone


class PushConfigError(Exception):
    """Our Firebase credentials are missing or refused. Nothing can be sent until they are fixed."""


@dataclass(frozen=True)
class PushMessage:
    title: str
    body: str
    data: dict[str, str] = field(default_factory=dict)  # FCM data values must be strings


class PushSender(Protocol):
    def send(self, token: str, message: PushMessage) -> Outcome: ...


def _token_hint(token: str) -> str:
    """Enough of a token to tell phones apart in the log, not enough to use it."""
    return f"…{token[-8:]}"


class LogSender:
    """PUSH_PROVIDER=log: report that a push would be sent. Only the type and id are logged: the title
    and body name medicines and patients, which must not end up in server logs."""

    def send(self, token: str, message: PushMessage) -> Outcome:
        logger.info(
            "PUSH_PROVIDER=log, so this push was NOT sent to phone %s: type=%s notification=%s",
            _token_hint(token),
            message.data.get("type", "-"),
            message.data.get("notification_id", "-"),
        )
        return Outcome.SENT


class FcmSender:
    """Firebase Cloud Messaging HTTP v1 with a service account."""

    def __init__(
        self,
        service_account: dict,
        *,
        client: httpx.Client | None = None,
        clock: Callable[[], float] = time.time,
    ) -> None:
        missing = [
            key for key in ("project_id", "client_email", "private_key") if not service_account.get(key)
        ]
        if missing:
            raise PushConfigError(f"The Firebase service account JSON has no {', '.join(missing)}.")
        token_url = service_account.get("token_uri") or GOOGLE_TOKEN_URL
        if token_url != GOOGLE_TOKEN_URL:  # never post our signed assertion anywhere else
            raise PushConfigError(f"The Firebase service account token_uri must be {GOOGLE_TOKEN_URL}.")
        self._account = service_account
        self._token_url = token_url
        self._send_url = FCM_SEND_URL.format(project_id=service_account["project_id"])
        self._http = client or httpx.Client(timeout=TIMEOUT_SECONDS)
        self._clock = clock
        self._access_token: str | None = None
        self._expires_at = 0.0

    # ------------------------------------------------------------ OAuth

    def _assertion(self, now: int) -> str:
        headers = {"kid": self._account["private_key_id"]} if self._account.get("private_key_id") else None
        claims = {
            "iss": self._account["client_email"],
            "scope": FCM_SCOPE,
            "aud": self._token_url,
            "iat": now,
            "exp": now + 3600,
        }
        try:
            return jwt.encode(claims, self._account["private_key"], algorithm="RS256", headers=headers)
        except (ValueError, TypeError, jwt.PyJWTError) as exc:
            raise PushConfigError("The Firebase service account private_key could not be read.") from exc

    def _access(self, *, renew: bool = False) -> str:
        """A valid access token. Raises PushConfigError if Google refuses us, httpx.HTTPError if it is
        unreachable or busy."""
        now = self._clock()
        if not renew and self._access_token and now < self._expires_at - ACCESS_TOKEN_MARGIN_SECONDS:
            return self._access_token
        response = self._http.post(
            self._token_url,
            data={"grant_type": JWT_BEARER_GRANT, "assertion": self._assertion(int(now))},
            timeout=TIMEOUT_SECONDS,
        )
        if response.status_code in RETRY_STATUSES:
            raise httpx.HTTPStatusError(
                "Google token endpoint busy", request=response.request, response=response
            )
        if not response.is_success:
            raise PushConfigError(
                "Google refused the Firebase service account: "
                f"HTTP {response.status_code} {response.text[:200]}"
            )
        body = response.json()  # an unexpected body raises ValueError/KeyError: send() retries later
        self._access_token = str(body["access_token"])
        self._expires_at = now + float(body.get("expires_in", 3600))
        return self._access_token

    # ------------------------------------------------------------ send

    @staticmethod
    def _payload(token: str, message: PushMessage) -> dict:
        return {
            "message": {
                "token": token,
                "notification": {"title": message.title, "body": message.body},
                "data": message.data,
                "android": {
                    "priority": "high",
                    # PRIVATE: a phone set to "hide sensitive content" shows no medicine names when locked.
                    "notification": {"channel_id": ANDROID_CHANNEL_ID, "visibility": "PRIVATE"},
                },
                "apns": {"headers": {"apns-priority": "10"}, "payload": {"aps": {"sound": "default"}}},
            }
        }

    def _post(self, token: str, message: PushMessage, *, renew: bool = False) -> httpx.Response:
        return self._http.post(
            self._send_url,
            json=self._payload(token, message),
            headers={"Authorization": f"Bearer {self._access(renew=renew)}"},
            timeout=TIMEOUT_SECONDS,
        )

    def send(self, token: str, message: PushMessage) -> Outcome:
        try:
            response = self._post(token, message)
            if response.status_code == 401 and THIRD_PARTY_AUTH_ERROR not in _fcm_error(response)[2]:
                response = self._post(token, message, renew=True)  # our access token expired early
        except (httpx.HTTPError, ValueError, KeyError, TypeError) as exc:
            # Unreachable, busy, or an answer we don't understand: try again on the next run.
            logger.warning("FCM unreachable for phone %s: %s", _token_hint(token), exc.__class__.__name__)
            return Outcome.RETRY
        if response.is_success:
            return Outcome.SENT
        return self._classify(token, response)

    @staticmethod
    def _classify(token: str, response: httpx.Response) -> Outcome:
        status, message, codes = _fcm_error(response)
        if codes & DEAD_TOKEN_CODES or (response.status_code == 404 and status == "NOT_FOUND"):
            return Outcome.BAD_TOKEN
        if "INVALID_ARGUMENT" in codes | {status} and "token" in message.lower():
            return Outcome.BAD_TOKEN
        if response.status_code in RETRY_STATUSES:
            return Outcome.RETRY
        if THIRD_PARTY_AUTH_ERROR in codes:
            # Apple refused: no APNs key uploaded in Firebase yet. Only iPhones are affected.
            logger.error(
                "FCM could not reach Apple for phone %s: upload an APNs key (docs/PUSH.md)",
                _token_hint(token),
            )
            return Outcome.FAILED
        if "SENDER_ID_MISMATCH" in codes:
            # The phone belongs to another Firebase project than our service account. Not deleted: with a
            # wrong service account that would wipe every phone.
            logger.error(
                "FCM: phone %s is from another Firebase project than the service account", _token_hint(token)
            )
            return Outcome.FAILED
        if response.status_code in (401, 403):
            raise PushConfigError(f"FCM refused our credentials: HTTP {response.status_code} {message[:200]}")
        logger.error(
            "FCM refused a push to phone %s: HTTP %s %s %s",
            _token_hint(token),
            response.status_code,
            status,
            message[:300],
        )
        return Outcome.FAILED

    def close(self) -> None:
        self._http.close()


def _fcm_error(response: httpx.Response) -> tuple[str, str, set[str]]:
    """(status, message, FCM error codes) of an FCM error answer; empty when the body isn't one."""
    try:
        body = response.json()
    except ValueError:
        return "", "", set()
    error = body.get("error") if isinstance(body, dict) else None
    if not isinstance(error, dict):
        return "", "", set()
    details = error.get("details")
    codes = {
        str(detail.get("errorCode"))
        for detail in (details if isinstance(details, list) else [])
        if isinstance(detail, dict) and str(detail.get("@type", "")).endswith("FcmError")
    }
    return str(error.get("status", "")), str(error.get("message", "")), codes


def load_service_account() -> dict:
    """The service account from FCM_SERVICE_ACCOUNT_JSON or FCM_SERVICE_ACCOUNT_FILE."""
    try:
        if settings.fcm_service_account_json:
            return json.loads(settings.fcm_service_account_json)
        if settings.fcm_service_account_file:
            return json.loads(settings.fcm_service_account_file.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise PushConfigError(
            f"The Firebase service account could not be read: {exc.__class__.__name__}"
        ) from exc
    raise PushConfigError("PUSH_PROVIDER=fcm needs FCM_SERVICE_ACCOUNT_FILE or FCM_SERVICE_ACCOUNT_JSON.")


def make_sender() -> PushSender:
    """The sender for PUSH_PROVIDER. Raises PushConfigError when fcm is chosen without usable credentials."""
    if settings.push_provider == "fcm":
        return FcmSender(load_service_account())
    return LogSender()


_sender: PushSender | None = None


def get_sender() -> PushSender:
    """One sender per process, so the FCM access token is reused between runs."""
    global _sender
    if _sender is None:
        _sender = make_sender()
    return _sender


def reset_sender() -> None:
    """Forget the cached sender (tests, or after changing the settings)."""
    global _sender
    close = getattr(_sender, "close", None)
    if close is not None:
        close()
    _sender = None
