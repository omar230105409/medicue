"""Request bodies over MAX_REQUEST_BYTES are refused before anything parses them."""

import asyncio
import json

import pytest

from app.config import settings
from app.main import app

LIMIT = settings.max_request_bytes
UPLOAD = "/api/v1/device-api/snapshots"
LOGIN = "/api/v1/auth/login"


def call(path: str, headers: list[tuple[bytes, bytes]], receive) -> tuple[int, dict]:
    """Run one request straight against the app: the test client would read the whole body first."""
    sent = []

    async def send(message):
        sent.append(message)

    scope = {
        "type": "http",
        "asgi": {"version": "3.0"},
        "http_version": "1.1",
        "method": "POST",
        "scheme": "http",
        "path": path,
        "raw_path": path.encode(),
        "query_string": b"",
        "root_path": "",
        "headers": [(b"host", b"test"), *headers],
        "client": ("127.0.0.1", 1),
        "server": ("test", 80),
    }
    asyncio.run(app(scope, receive, send))
    assert [m["type"] for m in sent] == ["http.response.start", "http.response.body"]  # one answer only
    return sent[0]["status"], json.loads(sent[1]["body"])


def test_the_limit_leaves_room_for_a_full_size_photo():
    assert settings.snapshot_max_bytes + 10_000 < LIMIT


@pytest.mark.parametrize("path", [UPLOAD, LOGIN])
def test_large_body_is_refused_without_an_account(client, path):
    response = client.post(path, content=b"x" * (LIMIT + 1), headers={"Origin": "https://app.example"})
    assert (response.status_code, response.json()["code"]) == (413, "REQUEST_TOO_LARGE")
    assert "access-control-allow-origin" in response.headers


def test_large_declared_body_is_refused_before_it_is_read():
    async def receive():
        pytest.fail("the body was read")

    status, body = call(UPLOAD, [(b"content-length", str(LIMIT + 1).encode())], receive)
    assert (status, body["code"]) == (413, "REQUEST_TOO_LARGE")


@pytest.mark.parametrize(
    ("path", "content_type"), [(UPLOAD, b"multipart/form-data; boundary=b"), (LOGIN, b"application/json")]
)
def test_body_of_unknown_length_is_cut_off_at_the_limit(path, content_type):
    """No Content-Length: the bytes are counted as they arrive and reading stops at the limit."""
    chunk = 50_000
    chunks_read = 0

    async def receive():
        nonlocal chunks_read
        chunks_read += 1
        start = b'--b\r\nContent-Disposition: form-data; name="image"; filename="a.jpg"\r\n\r\n'
        return {
            "type": "http.request",
            "body": start if chunks_read == 1 else b"x" * chunk,
            "more_body": chunks_read < 1000,  # 50 MB if nothing stops it
        }

    status, body = call(path, [(b"content-type", content_type)], receive)
    assert (status, body["code"]) == (413, "REQUEST_TOO_LARGE")
    assert chunks_read <= LIMIT // chunk + 2


def test_a_body_at_the_limit_still_reaches_the_route(client):
    response = client.post(LOGIN, content=b" " * LIMIT, headers={"Content-Type": "application/json"})
    assert response.status_code == 422
