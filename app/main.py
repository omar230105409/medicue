#
# Author(s): Omar Gamal Atta Atta Bishr <https://github.com/omar230105409>, MediCue backend team
#
import logging

from fastapi import APIRouter, FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from slowapi.errors import RateLimitExceeded

from app.config import settings
from app.core.body_limit import BodyLimitMiddleware
from app.core.rate_limit import limiter, rate_limit_exceeded_handler
from app.exceptions import AppError
from app.routers import (
    auth,
    camera,
    caregivers,
    catalog,
    chat,
    device_api,
    devices,
    doses,
    medicine,
    notifications,
    reports,
    schedules,
    sync,
    users,
)

API_PREFIX = "/api/v1"

DESCRIPTION = (
    "Backend for the MediCue smart pill bottle and mobile app. "
    "MediCue gives information only and does not replace a doctor or pharmacist."
)


LOG_FORMAT = "%(asctime)s %(levelname)s [%(name)s] %(message)s"


def create_app() -> FastAPI:
    # uvicorn configures only its own loggers, so the app's INFO logs (for example the password
    # reset email in dev mode, when no Brevo key is set) would be dropped. No-op if already set up.
    logging.basicConfig(level=logging.INFO, format=LOG_FORMAT)
    app = FastAPI(title=settings.app_name, version="0.1.0", description=DESCRIPTION)
    app.state.limiter = limiter
    app.add_exception_handler(RateLimitExceeded, rate_limit_exceeded_handler)

    app.add_middleware(BodyLimitMiddleware, max_bytes=settings.max_request_bytes)

    # Added last, so it is the outermost and even a refused request gets its CORS headers.
    origins = settings.cors_origin_list
    app.add_middleware(
        CORSMiddleware,
        allow_origins=origins,
        allow_credentials="*" not in origins,
        allow_methods=["*"],
        allow_headers=["*"],
    )

    @app.exception_handler(AppError)
    async def app_error_handler(_: Request, exc: AppError) -> JSONResponse:
        headers = {"WWW-Authenticate": "Bearer"} if exc.status_code == 401 else None
        # Some errors add fields, e.g. DUPLICATE_SNAPSHOT carries the stored snapshot_id.
        content = {**getattr(exc, "extra", {}), "detail": exc.detail, "code": exc.code}
        return JSONResponse(status_code=exc.status_code, content=content, headers=headers)

    @app.exception_handler(RequestValidationError)
    async def validation_error_handler(_: Request, exc: RequestValidationError) -> JSONResponse:
        errors = [{k: v for k, v in err.items() if k != "ctx"} for err in exc.errors()]
        return JSONResponse(status_code=422, content={"detail": errors, "code": "VALIDATION_ERROR"})

    v1 = APIRouter(prefix=API_PREFIX)

    @v1.get("/health", tags=["ops"])
    def health() -> dict[str, str]:
        return {"status": "ok"}

    v1.include_router(auth.router)
    v1.include_router(users.router)
    v1.include_router(catalog.router)
    v1.include_router(medicine.router)
    v1.include_router(devices.router)
    v1.include_router(schedules.router)
    v1.include_router(doses.router)
    v1.include_router(device_api.router)
    v1.include_router(camera.router)
    v1.include_router(caregivers.router)
    v1.include_router(notifications.router)
    v1.include_router(reports.router)
    v1.include_router(sync.router)
    v1.include_router(chat.router)
    app.include_router(v1)

    @app.get("/health", tags=["ops"], include_in_schema=False)
    def root_health() -> dict[str, str]:
        return {"status": "ok"}

    return app


app = create_app()
