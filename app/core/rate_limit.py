"""Per-IP rate limits on endpoints that can be abused by guessing (slowapi, in-memory).

In-memory counters are per process: with several API workers each has its own budget, which is
fine for the prototype. Use a shared store (Redis) if the API is scaled out.
"""

from fastapi import Request
from fastapi.responses import JSONResponse
from slowapi import Limiter
from slowapi.errors import RateLimitExceeded
from slowapi.util import get_remote_address

from app.config import settings

LOGIN_LIMIT = "5/minute"  # password guessing
REGISTER_LIMIT = "5/minute"  # account spam
PAIR_LIMIT = "10/minute"  # pairing-code guessing (codes also die after 5 misses)
ADD_CAREGIVER_LIMIT = "10/minute"  # probing which emails have accounts
FORGOT_PASSWORD_LIMIT = "5/minute"  # email bombing (also at most 3 codes per account per hour)
RESET_PASSWORD_LIMIT = "10/minute"  # reset-code guessing (codes also die after 5 misses)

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
