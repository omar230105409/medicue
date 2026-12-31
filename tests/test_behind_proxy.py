"""app/behind_proxy.py: each visitor has their own login limit, and nobody can fake a new address."""

import pytest
from fastapi import FastAPI, Request
from fastapi.testclient import TestClient
from uvicorn.middleware.proxy_headers import ProxyHeadersMiddleware

from app.behind_proxy import RealIPMiddleware
from app.behind_proxy import app as hosted
from app.core.rate_limit import limiter
from app.main import app as api

EDGE = ("100.64.0.7", 40000)  # what the API sees as the other side of the connection
LOGIN = "/api/v1/auth/login"


def logins(app, headers: list[dict[str, str]]) -> list[int]:
    limiter.enabled = True
    limiter.reset()
    http = TestClient(app, client=EDGE)
    body = {"email": "nobody@example.com", "password": "wrong-password"}
    return [http.post(LOGIN, json=body, headers=each).status_code for each in headers]


def fake_chains(count: int = 6) -> list[dict[str, str]]:
    """One visitor (203.0.113.5) who sends a new made-up X-Forwarded-For every time, to a proxy that adds
    to that header instead of replacing it."""
    return [
        {"X-Forwarded-For": f"198.51.100.{n}, 203.0.113.5", "X-Real-IP": "203.0.113.5"} for n in range(count)
    ]


def test_a_fake_x_forwarded_for_does_not_skip_the_login_limit(client):
    assert logins(hosted, fake_chains()) == [401] * 5 + [429]


def test_why_not_uvicorns_own_setting(client):
    """FORWARDED_ALLOW_IPS=* takes the first, faked entry: six tries, never stopped. If this ever fails,
    uvicorn changed and app/behind_proxy.py may not be needed any more."""
    assert logins(ProxyHeadersMiddleware(api, trusted_hosts="*"), fake_chains()) == [401] * 6


def test_every_visitor_has_their_own_limit(client):
    first, second = {"X-Real-IP": "203.0.113.5"}, {"X-Real-IP": "2001:db8::5"}
    assert logins(hosted, [first] * 6 + [second]) == [401] * 5 + [429, 401]


@pytest.mark.parametrize("value", [None, "", "not-an-address", "1.2.3.4, 5.6.7.8"])
def test_without_a_usable_address_the_limit_is_shared_not_skipped(client, value):
    tries = [{"X-Forwarded-For": f"198.51.100.{n}"} for n in range(6)]
    if value is not None:
        tries = [{**each, "X-Real-IP": value} for each in tries]
    assert logins(hosted, tries) == [401] * 5 + [429]


def test_a_repeated_header_is_not_believed(client):
    limiter.enabled = True
    http = TestClient(hosted, client=EDGE)
    body = {"email": "nobody@example.com", "password": "wrong-password"}
    codes = [
        http.post(
            LOGIN, json=body, headers=[("X-Real-IP", f"198.51.100.{n}"), ("X-Real-IP", "203.0.113.5")]
        ).status_code
        for n in range(6)
    ]
    assert codes == [401] * 5 + [429]


def test_links_use_https_when_the_visitor_did():
    seen = FastAPI()

    @seen.get("/")
    def base(request: Request) -> str:
        return str(request.base_url)

    http = TestClient(RealIPMiddleware(seen))
    assert http.get("/", headers={"X-Forwarded-Proto": "https"}).json().startswith("https://")
    assert http.get("/").json().startswith("http://")
