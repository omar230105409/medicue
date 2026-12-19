"""Cross-cutting checks: every route is protected, abuse-prone routes are rate limited,
and the API contract can be exported."""

import json
import re

import pytest
from fastapi.routing import APIRoute

from app.core.rate_limit import limiter
from app.main import app
from scripts import export_openapi
from tests.conftest import PASSWORD
from tests.factories import make_device

PUBLIC = {
    "/api/v1/health",
    "/health",
    "/api/v1/auth/register",
    "/api/v1/auth/login",
    "/api/v1/auth/google",
    "/api/v1/auth/refresh",
    "/api/v1/auth/logout",
    "/api/v1/auth/forgot-password",
    "/api/v1/auth/reset-password",
}
SAMPLE_UUID = "00000000-0000-4000-8000-000000000000"


def protected_routes():
    for route in app.routes:
        if not isinstance(route, APIRoute) or route.path in PUBLIC or not route.path.startswith("/api/v1"):
            continue
        for method in sorted(route.methods - {"HEAD", "OPTIONS"}):
            yield method, route.path


def fill(path: str) -> str:
    path = path.replace("{slot_number}", "1").replace("{item_id}", "1")
    path = path.replace("{notification_id}", "dose_missed:x")
    return re.sub(r"\{[a-z_]+\}", SAMPLE_UUID, path)


ROUTES = list(protected_routes())


def test_the_matrix_covers_the_whole_api():
    assert len(ROUTES) >= 45  # guards against the generator silently finding nothing
    assert any(path.startswith("/api/v1/device-api") for _, path in ROUTES)


@pytest.mark.parametrize(("method", "path"), ROUTES, ids=[f"{m} {p}" for m, p in ROUTES])
def test_every_route_rejects_callers_without_credentials(client, method, path):
    response = client.request(method, fill(path), json={})
    assert response.status_code == 401, response.text
    expected = "DEVICE_AUTH_FAILED" if path.startswith("/api/v1/device-api") else "NOT_AUTHENTICATED"
    assert response.json()["code"] == expected


@pytest.fixture
def rate_limits_on():
    limiter.reset()
    limiter.enabled = True
    yield
    limiter.enabled = False
    limiter.reset()


def test_login_is_rate_limited(rate_limits_on, client, user):
    body = {"email": user.email, "password": "wrong-password"}
    codes = [client.post("/api/v1/auth/login", json=body).status_code for _ in range(6)]
    assert codes == [401] * 5 + [429]
    response = client.post("/api/v1/auth/login", json={"email": user.email, "password": PASSWORD})
    assert response.status_code == 429  # even the right password waits
    assert response.json()["code"] == "RATE_LIMITED"
    assert response.headers["Retry-After"] == "60"


def test_register_is_rate_limited(rate_limits_on, client):
    def register(n):
        body = {"email": f"spam{n}@example.com", "password": PASSWORD, "full_name": "S", "consent": True}
        return client.post("/api/v1/auth/register", json=body).status_code

    assert [register(n) for n in range(6)] == [201] * 5 + [429]


def test_password_reset_is_rate_limited(rate_limits_on, client, monkeypatch):
    from app.services import email_service

    monkeypatch.setattr(email_service, "send_email", lambda *a, **k: None)
    forgot = [
        client.post("/api/v1/auth/forgot-password", json={"email": f"x{n}@example.com"}).status_code
        for n in range(6)
    ]
    assert forgot == [202] * 5 + [429]

    body = {"email": "x@example.com", "code": "000000", "new_password": PASSWORD}
    guesses = [client.post("/api/v1/auth/reset-password", json=body).status_code for _ in range(11)]
    assert guesses == [400] * 10 + [429]


def test_pairing_and_caregiver_lookup_are_rate_limited(rate_limits_on, client, db, auth_headers):
    make_device(db)
    pair = {"serial_number": "MC-NOPE", "pairing_code": "000000"}
    codes = [
        client.post("/api/v1/devices/pair", headers=auth_headers, json=pair).status_code for _ in range(11)
    ]
    assert codes == [400] * 10 + [429]

    probe = [
        client.post(
            "/api/v1/caregivers", headers=auth_headers, json={"email": f"x{n}@example.com"}
        ).status_code
        for n in range(11)
    ]
    assert probe == [404] * 10 + [429]


def test_openapi_export(tmp_path, capsys):
    out = tmp_path / "openapi.json"
    assert export_openapi.main([str(out)]) == 0
    spec = json.loads(out.read_text(encoding="utf-8"))
    assert spec["info"]["title"]
    for path in (
        "/api/v1/auth/login",
        "/api/v1/device-api/events",
        "/api/v1/caregivers",
        "/api/v1/notifications",
    ):
        assert path in spec["paths"]
    assert "OpenAPI written to" in capsys.readouterr().out


def test_openapi_export_default_path(monkeypatch, tmp_path):
    target = tmp_path / "docs" / "openapi.json"
    monkeypatch.setattr(export_openapi, "DEFAULT_PATH", target)
    monkeypatch.setattr("sys.argv", ["export_openapi"])
    assert export_openapi.main() == 0
    assert target.exists()
