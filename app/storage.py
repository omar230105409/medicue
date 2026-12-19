"""Where bottle photos are kept: local disk (development, tests) or a private Supabase Storage bucket.

Photos never go into Postgres. Code elsewhere uses only get_storage() and the Storage protocol below.
Keys are relative paths such as "<device_id>/2026/11/29/<capture_id>.jpg".
"""

import contextlib
import functools
import re
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Protocol
from urllib.parse import quote, urlencode

import httpx
import jwt

from app.config import settings
from app.exceptions import Unauthorized

# The route in app/routers/camera.py that serves local files to holders of a signed link.
LOCAL_FILE_PATH = "/api/v1/snapshots/file"
FILE_TOKEN_TYPE = "snapshot_file"
SUPABASE_TIMEOUT = httpx.Timeout(10.0, connect=5.0)

# Path segments of safe characters that never start with a dot (so no "." or ".."), no leading slash,
# no backslashes or drive letters.
_KEY_PATTERN = re.compile(r"^[A-Za-z0-9_-][A-Za-z0-9_.-]*(/[A-Za-z0-9_-][A-Za-z0-9_.-]*)*$")


class Storage(Protocol):
    def put(self, key: str, data: bytes, content_type: str = "image/jpeg") -> None: ...

    def get(self, key: str) -> bytes: ...

    def delete(self, key: str) -> None:
        """Delete the object. Deleting a missing key is not an error."""

    def signed_url(self, key: str, expires_in: int) -> str:
        """A URL the app can open for expires_in seconds without other credentials."""


class StorageError(Exception):
    """The storage backend failed (network, permissions, bad key...)."""


class ObjectNotFound(StorageError):
    """No object is stored under this key."""


def check_key(key: str) -> str:
    """Reject keys that could escape the storage root or the bucket."""
    if not _KEY_PATTERN.fullmatch(key):
        raise StorageError(f"Invalid storage key: {key!r}")
    return key


# ---------------------------------------------------------------- signed links for local files


def make_file_token(key: str, expires_in: int, now: datetime | None = None) -> str:
    """A JWT bound to one key and an expiry, signed with the API's secret."""
    issued = now or datetime.now(UTC)
    payload = {"type": FILE_TOKEN_TYPE, "key": key, "exp": issued + timedelta(seconds=expires_in)}
    return jwt.encode(payload, settings.jwt_secret, algorithm=settings.jwt_algorithm)


def read_file_token(token: str) -> str:
    """The key a file token grants, or Unauthorized if it is forged, expired or another token type."""
    try:
        payload = jwt.decode(
            token,
            settings.jwt_secret,
            algorithms=[settings.jwt_algorithm],
            options={"require": ["exp", "type", "key"]},
        )
    except jwt.InvalidTokenError as exc:
        raise Unauthorized("This photo link is invalid or has expired.", code="PHOTO_LINK_INVALID") from exc
    if payload["type"] != FILE_TOKEN_TYPE or not isinstance(payload["key"], str):
        raise Unauthorized("This photo link is invalid or has expired.", code="PHOTO_LINK_INVALID")
    return payload["key"]


# ---------------------------------------------------------------- backends


class LocalStorage:
    """Files under a directory on this machine. Links point at the API, which checks the token."""

    def __init__(self, root: Path, base_url: str = ""):
        self.root = Path(root).resolve()
        self.base_url = base_url.rstrip("/")

    def _path(self, key: str) -> Path:
        path = (self.root / check_key(key)).resolve()
        if not path.is_relative_to(self.root):  # pragma: no cover - check_key already blocks this
            raise StorageError(f"Invalid storage key: {key!r}")
        return path

    def put(self, key: str, data: bytes, content_type: str = "image/jpeg") -> None:
        path = self._path(key)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)

    def get(self, key: str) -> bytes:
        path = self._path(key)
        if not path.is_file():
            raise ObjectNotFound(key)
        return path.read_bytes()

    def delete(self, key: str) -> None:
        self._path(key).unlink(missing_ok=True)

    def signed_url(self, key: str, expires_in: int) -> str:
        """A relative API URL unless base_url was given; the router makes it absolute."""
        token = make_file_token(check_key(key), expires_in)
        return f"{self.base_url}{LOCAL_FILE_PATH}?{urlencode({'token': token})}"


class SupabaseStorage:
    """A private Supabase Storage bucket, reached with the service-role key (server only)."""

    def __init__(
        self,
        url: str,
        service_key: str,
        bucket: str,
        transport: httpx.BaseTransport | None = None,
    ):
        self.url = url.rstrip("/")
        self.bucket = bucket
        self.client = httpx.Client(
            base_url=f"{self.url}/storage/v1",
            headers={"Authorization": f"Bearer {service_key}", "apikey": service_key},
            timeout=SUPABASE_TIMEOUT,
            transport=transport,
        )

    def _bucket_key(self, key: str) -> str:
        return f"{quote(self.bucket, safe='')}/{quote(check_key(key), safe='/')}"

    def _send(self, method: str, path: str, **kwargs) -> httpx.Response:
        try:
            response = self.client.request(method, path, **kwargs)
        except httpx.HTTPError as exc:
            raise StorageError(f"Supabase Storage unreachable: {exc}") from exc
        if response.status_code == 404:
            raise ObjectNotFound(path)
        if response.is_error:
            raise StorageError(f"Supabase Storage {method} failed: {response.status_code} {response.text}")
        return response

    def put(self, key: str, data: bytes, content_type: str = "image/jpeg") -> None:
        """Upload, replacing an object already stored under the key. If the upload worked but the database
        commit after it failed, the bottle's resend of the same capture_id must succeed, not get 409/503.
        Duplicates are still impossible: device_snapshots is unique on (device_id, capture_id), and the key
        is made from those, so a key is only overwritten when no row points at it."""
        self._send(
            "POST",
            f"/object/{self._bucket_key(key)}",
            content=data,
            headers={"Content-Type": content_type, "x-upsert": "true"},
        )

    def get(self, key: str) -> bytes:
        return self._send("GET", f"/object/{self._bucket_key(key)}").content

    def delete(self, key: str) -> None:
        check_key(key)
        with contextlib.suppress(ObjectNotFound):  # already gone
            self._send("DELETE", f"/object/{quote(self.bucket, safe='')}", json={"prefixes": [key]})

    def signed_url(self, key: str, expires_in: int) -> str:
        response = self._send("POST", f"/object/sign/{self._bucket_key(key)}", json={"expiresIn": expires_in})
        signed = response.json().get("signedURL")
        if not signed:
            raise StorageError("Supabase Storage returned no signedURL.")
        return f"{self.url}/storage/v1{signed}"


@functools.cache
def get_storage() -> Storage:
    """The configured backend, built once. Tests call get_storage.cache_clear() after changing settings."""
    if settings.storage_backend == "supabase":
        if not settings.supabase_url or not settings.supabase_service_role_key:
            raise RuntimeError("STORAGE_BACKEND=supabase needs SUPABASE_URL and SUPABASE_SERVICE_ROLE_KEY.")
        return SupabaseStorage(
            settings.supabase_url, settings.supabase_service_role_key, settings.snapshot_bucket
        )
    return LocalStorage(settings.storage_local_dir)
