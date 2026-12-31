"""app/behind_proxy.py: each visitor has their own login limit, and nobody can invent a new address."""

import pytest
from fastapi import FastAPI, Request
from fastapi.testclient import TestClient
from uvicorn.middleware.proxy_headers import ProxyHeadersMiddleware

from app.behind_proxy import UNKNOWN, BehindProxy, heroku, last_forwarded_for, railway, real_ip
from app.core.rate_limit import limiter
from app.main import app as api

LOGIN = "/api/v1/auth/login"
ME = "203.0.113.5"  # the visitor's true address, as the host's proxy sees it
LIMITED = [401] * 5 + [429]
NOT_LIMITED = [401] * 6


def logins(app, requests: list[list[tuple[str, str]]]) -> list[int]:
    """One wrong login per list of headers. Every request arrives from another machine of the proxy."""
    limiter.enabled = True
    limiter.reset()
    body = {"email": "nobody@example.com", "password": "wrong-password"}
    return [
        TestClient(app, client=(f"10.1.0.{n}", 40000)).post(LOGIN, json=body, headers=headers).status_code
        for n, headers in enumerate(requests)
    ]


def six(make) -> list[list[tuple[str, str]]]:
    """Six requests; `make` gets a new invented address each time."""
    return [make(f"198.51.100.{n}") for n in range(6)]


# What reaches the API when one visitor sends invented headers: `ME` is what the proxy itself wrote.
HEROKU_TRICKS = {
    "a fake entry in front": lambda fake: [("X-Forwarded-For", f"{fake}, {ME}")],
    "many fake entries": lambda fake: [("X-Forwarded-For", f"{fake},{fake} , 10.0.0.1,{ME}")],
    "their own X-Real-IP": lambda fake: [("X-Real-IP", fake), ("X-Forwarded-For", ME)],
    "other headers": lambda fake: [("Forwarded", f"for={fake}"), ("X-Forwarded-For", ME)],
    "the header twice": lambda fake: [("X-Forwarded-For", fake), ("X-Forwarded-For", ME)],
    "twice, the other way round": lambda fake: [("X-Forwarded-For", ME), ("X-Forwarded-For", fake)],
}
RAILWAY_TRICKS = {
    "their own X-Forwarded-For": lambda fake: [("X-Forwarded-For", fake), ("X-Real-IP", ME)],
    "the header twice": lambda fake: [("X-Real-IP", fake), ("X-Real-IP", ME)],
}


@pytest.mark.parametrize("trick", HEROKU_TRICKS)
def test_heroku_login_limit_holds(client, trick):
    assert logins(heroku, six(HEROKU_TRICKS[trick])) == LIMITED


@pytest.mark.parametrize("trick", RAILWAY_TRICKS)
def test_railway_login_limit_holds(client, trick):
    assert logins(railway, six(RAILWAY_TRICKS[trick])) == LIMITED


def test_the_source_belongs_to_the_host(client):
    """With the other host's app the limit can be skipped, so the start command must name the right one."""
    assert logins(railway, six(HEROKU_TRICKS["their own X-Real-IP"])) == NOT_LIMITED


def test_why_not_uvicorns_own_setting(client):
    """FORWARDED_ALLOW_IPS=* takes the first, invented entry. If this ever fails, uvicorn changed and
    app/behind_proxy.py may not be needed any more."""
    uvicorns = ProxyHeadersMiddleware(api, trusted_hosts="*")
    assert logins(uvicorns, six(HEROKU_TRICKS["a fake entry in front"])) == NOT_LIMITED


@pytest.mark.parametrize("app", [heroku, railway], ids=["heroku", "railway"])
@pytest.mark.parametrize("value", [None, "", "not-an-address", "1.2.3.4:80", f"{ME},"])
def test_without_a_usable_address_the_limit_is_shared_not_skipped(client, app, value):
    headers = [] if value is None else [("X-Forwarded-For", value), ("X-Real-IP", value)]
    assert logins(app, six(lambda fake: headers)) == LIMITED


@pytest.mark.parametrize(("app", "header"), [(heroku, "X-Forwarded-For"), (railway, "X-Real-IP")])
def test_every_visitor_has_their_own_limit(client, app, header):
    assert logins(app, [[(header, ME)]] * 6 + [[(header, "203.0.113.6")]]) == [*LIMITED, 401]


@pytest.mark.parametrize(
    ("value", "address"),
    [
        (ME, ME),
        (f"::ffff:{ME}", ME),
        ("2001:db8:1:2:aaaa::1", "2001:db8:1:2::"),
        ("2001:db8:1:2:bbbb::9", "2001:db8:1:2::"),  # the same home, so the same limit
        ("", UNKNOWN),
    ],
)
def test_addresses(value, address):
    assert last_forwarded_for([(b"x-forwarded-for", value.encode())]) == address
    assert real_ip([(b"x-real-ip", value.encode())]) == address


def test_links_use_https_when_the_visitor_did():
    seen = FastAPI()

    @seen.get("/")
    def base(request: Request) -> str:
        return str(request.base_url)

    with TestClient(BehindProxy(seen, last_forwarded_for)) as http:
        assert http.get("/", headers={"X-Forwarded-Proto": "https"}).json().startswith("https://")
        assert http.get("/").json().startswith("http://")
