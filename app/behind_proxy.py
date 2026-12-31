"""The API behind a host's proxy: one app per host, chosen by name in the start command.

    uvicorn app.behind_proxy:heroku     # Heroku (heroku.yml)
    uvicorn app.behind_proxy:railway    # Railway

Behind a proxy every request comes from the proxy's address, so the visitor's address must be read from a
header, or everybody would share one login limit. Visitors can send such headers too. So each host has exactly
one source, the part that its proxy writes itself, and nothing else is ever looked at:

- Heroku adds the address it sees at the right end of X-Forwarded-For; everything to the left can be invented.
  It doesn't touch X-Real-IP, so that header is ignored there.
  https://devcenter.heroku.com/articles/http-routing#heroku-headers
- Railway sets X-Real-IP. https://docs.railway.com/networking/public-networking/specs-and-limits

If the header is missing, not an address, or there more than once (nobody says which one the proxy wrote),
the request counts for one limit that all such requests share: too strict, never skipped.

Don't use uvicorn's FORWARDED_ALLOW_IPS=* instead: it believes the FIRST entry of X-Forwarded-For. On a laptop
use `app.main:app`: there no proxy writes these headers.
"""

import ipaddress
from collections.abc import Callable

from starlette.types import ASGIApp, Receive, Scope, Send

from app.main import app as api

UNKNOWN = "unknown"  # the shared limit


def last_forwarded_for(headers: list[tuple[bytes, bytes]]) -> str:
    return _address(_only(headers, b"x-forwarded-for").rpartition(b",")[2])


def real_ip(headers: list[tuple[bytes, bytes]]) -> str:
    return _address(_only(headers, b"x-real-ip"))


def _only(headers: list[tuple[bytes, bytes]], wanted: bytes) -> bytes:
    values = [value for name, value in headers if name == wanted]
    return values[0] if len(values) == 1 else b""


def _address(value: bytes) -> str:
    try:
        address = ipaddress.ip_address(value.decode("latin-1").strip())
    except ValueError:
        return UNKNOWN
    if isinstance(address, ipaddress.IPv6Address):
        if address.ipv4_mapped is not None:
            return str(address.ipv4_mapped)
        # One home gets a whole /64 and may use a new address in it for every try, so count the /64.
        return str(ipaddress.ip_network((int(address), 64), strict=False).network_address)
    return str(address)


class BehindProxy:
    """Replaces the proxy's address with the visitor's, as `visitor` reads it from the headers."""

    def __init__(self, app: ASGIApp, visitor: Callable[[list[tuple[bytes, bytes]]], str]):
        self.app = app
        self.visitor = visitor

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] == "http":
            scope["client"] = (self.visitor(scope["headers"]), 0)
            if _only(scope["headers"], b"x-forwarded-proto") == b"https":
                scope["scheme"] = "https"  # the links the API makes start with https too
        await self.app(scope, receive, send)


heroku = BehindProxy(api, last_forwarded_for)
railway = BehindProxy(api, real_ip)
