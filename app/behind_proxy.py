"""The API for a host whose proxy names the visitor in X-Real-IP (Railway): `uvicorn app.behind_proxy:app`.

Behind a proxy every request comes from the proxy's address, so without this all visitors would share one
login limit. The address is taken from X-Real-IP only, which Railway's edge sets itself on every request.
X-Forwarded-For is not used: uvicorn's FORWARDED_ALLOW_IPS=* believes its FIRST entry, and that is the one
a visitor can send, so it would let anyone dodge the login limit with a new fake address each time.

Use it only where every request comes through such a proxy. On a laptop use `app.main:app`: there nobody
overwrites X-Real-IP. If the header is missing, repeated or not an address, the proxy's own address stays:
the limits are then shared and too strict, never skipped.
"""

import ipaddress

from starlette.types import ASGIApp, Receive, Scope, Send

from app.main import app as api


class RealIPMiddleware:
    def __init__(self, app: ASGIApp):
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] == "http":
            sent = [value for name, value in scope["headers"] if name == b"x-real-ip"]
            address = _address(sent[0]) if len(sent) == 1 else None
            if address is not None:
                scope["client"] = (address, 0)
            if (b"x-forwarded-proto", b"https") in scope["headers"]:
                scope["scheme"] = "https"  # the links the API makes start with https too
        await self.app(scope, receive, send)


def _address(value: bytes) -> str | None:
    try:
        return str(ipaddress.ip_address(value.decode("latin-1").strip()))
    except ValueError:
        return None


app = RealIPMiddleware(api)
