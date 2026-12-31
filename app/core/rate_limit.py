"""Rate limits (slowapi, in-memory): per IP on endpoints that can be abused by guessing, per bottle
on photo uploads, per account on push-notification endpoints.

In-memory counters are per process: with several API workers each has its own budget, which is
fine for the prototype. Use a shared store (Redis) if the API is scaled out.
"""

from fastapi import Request
from fastapi.responses import JSONResponse
from slowapi import Limiter
from slowapi.errors import RateLimitExceeded
from slowapi.util import get_remote_address

from app.config import settings
from app.core.security import decode_access_token
from app.exceptions import Unauthorized

LOGIN_LIMIT = "5/minute"  # password guessing
REGISTER_LIMIT = "5/minute"  # account spam
PAIR_LIMIT = "10/minute"  # pairing-code guessing (codes also die after 5 misses)
ADD_CAREGIVER_LIMIT = "10/minute"  # probing which emails have accounts
INVITE_LIMIT = "10/minute"  # invite codes, per account
ACCEPT_INVITE_LIMIT = "10/minute"  # invite-code guessing
FORGOT_PASSWORD_LIMIT = "5/minute"  # email bombing (also at most 3 codes per account per hour)
RESET_PASSWORD_LIMIT = "10/minute"  # reset-code guessing (codes also die after 5 misses)
CAMERA_TEST_LIMIT = "10/minute"  # reads a photo with the model: CPU and a database connection
SNAPSHOT_LIMIT = "10/minute"  # photo uploads, per bottle (one photo per drawer close is far below this)
CHAT_LIMIT = "20/minute"  # a question can look up a label online, per account
PUSH_TEST_LIMIT = "5/minute"  # test pushes cost FCM quota, per account
PUSH_TOKEN_LIMIT = "30/minute"  # phone registration / removal, per account (the app needs a few per login)


def device_key(request: Request) -> str:
    """Rate-limit key of the authenticated bottle (set by the route's device dependency), else the IP."""
    device_id = getattr(request.state, "rate_limit_device_id", None)
    return f"device:{device_id}" if device_id else get_remote_address(request)


def user_key(request: Request) -> str:
    """Rate-limit key of the signed-in account (from its access token), else the IP. Per account, so
    changing IP doesn't buy a new budget."""
    header = request.headers.get("authorization", "")
    scheme, _, token = header.partition(" ")
    if scheme.lower() == "bearer" and token:
        try:
            return f"user:{decode_access_token(token)['sub']}"
        except Unauthorized:
            pass
    return get_remote_address(request)


limiter = Limiter(key_func=get_remote_address, enabled=settings.rate_limit_enabled)


def rate_limit_exceeded_handler(_: Request, exc: RateLimitExceeded) -> JSONResponse:
    return JSONResponse(
        status_code=429,
        content={
            "detail": f"Too many attempts ({exc.detail}). Try again in a minute.",
            "code": "RATE_LIMITED",
        },
        headers={"Retry-After": "60"},
    )
