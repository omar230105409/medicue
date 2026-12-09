from fastapi import APIRouter, BackgroundTasks, Depends, Request, status
from sqlalchemy.orm import Session

from app.core.rate_limit import (
    FORGOT_PASSWORD_LIMIT,
    LOGIN_LIMIT,
    REGISTER_LIMIT,
    RESET_PASSWORD_LIMIT,
    limiter,
)
from app.database import get_db, get_session_factory
from app.schemas.auth import (
    ForgotPasswordRequest,
    ForgotPasswordResponse,
    GoogleSignInRequest,
    LoginRequest,
    LogoutRequest,
    RefreshRequest,
    RegisterRequest,
    ResetPasswordRequest,
    TokenResponse,
)
from app.schemas.user import UserOut
from app.services import auth_service, google_auth_service, password_reset_service

router = APIRouter(prefix="/auth", tags=["auth"])


@router.post("/register", response_model=UserOut, status_code=status.HTTP_201_CREATED)
@limiter.limit(REGISTER_LIMIT)
def register(request: Request, data: RegisterRequest, db: Session = Depends(get_db)):
    """Create an account and its default reminder settings. Limited to 5 per minute per IP."""
    return auth_service.register_user(db, data)


@router.post("/login", response_model=TokenResponse)
@limiter.limit(LOGIN_LIMIT)
def login(request: Request, data: LoginRequest, db: Session = Depends(get_db)):
    """Returns a 30-minute access token and a 14-day refresh token. Limited to 5 per minute per IP."""
    return auth_service.login(db, data)


@router.post("/google", response_model=TokenResponse)
@limiter.limit(LOGIN_LIMIT)
def google_sign_in(request: Request, data: GoogleSignInRequest, db: Session = Depends(get_db)):
    """Sign in with a Google ID token; returns the same tokens as /auth/login.

    An account already linked to this Google account is logged in. A password account with the same
    email is linked once the app sends its `password` (409 GOOGLE_LINK_NEEDS_PASSWORD asks for it,
    401 BAD_CREDENTIALS if it is wrong). A new Google user needs `role` and `consent: true`; without
    them the answer is 400 GOOGLE_SIGNUP_REQUIRED. 401 INVALID_GOOGLE_TOKEN or GOOGLE_EMAIL_UNVERIFIED;
    409 GOOGLE_ACCOUNT_MISMATCH when the email's account is linked to another Google account;
    503 GOOGLE_SIGN_IN_DISABLED (no GOOGLE_CLIENT_IDS) or GOOGLE_UNAVAILABLE. Limited to 5 per minute
    per IP, which also limits password guesses."""
    return google_auth_service.sign_in(db, data)


@router.post("/refresh", response_model=TokenResponse)
def refresh(data: RefreshRequest, db: Session = Depends(get_db)):
    """Exchange a refresh token for a new pair. The old refresh token stops working."""
    return auth_service.refresh(db, data.refresh_token)


@router.post("/logout", status_code=status.HTTP_204_NO_CONTENT)
def logout(data: LogoutRequest, db: Session = Depends(get_db)):
    """Revoke the refresh token. Safe to call twice."""
    auth_service.logout(db, data.refresh_token)


@router.post("/forgot-password", response_model=ForgotPasswordResponse, status_code=status.HTTP_202_ACCEPTED)
@limiter.limit(FORGOT_PASSWORD_LIMIT)
def forgot_password(
    request: Request,
    data: ForgotPasswordRequest,
    background_tasks: BackgroundTasks,
    session_factory=Depends(get_session_factory),
):
    """Email a 6-digit reset code (valid 15 minutes). Always 202 with the same body, so the answer
    never reveals whether the email has an account. At most 3 codes per account per hour and
    5 requests per minute per IP. The account lookup, the code and the email all happen after the
    response, so timing gives nothing away either."""
    background_tasks.add_task(password_reset_service.request_and_deliver, session_factory, data.email)
    return ForgotPasswordResponse(message=password_reset_service.FORGOT_PASSWORD_MESSAGE)


@router.post("/reset-password", status_code=status.HTTP_204_NO_CONTENT)
@limiter.limit(RESET_PASSWORD_LIMIT)
def reset_password(request: Request, data: ResetPasswordRequest, db: Session = Depends(get_db)):
    """Set a new password with the emailed code, then log out every session of the account.
    Any wrong, expired, used or burnt code (or unknown email) gives 400 INVALID_RESET_CODE.
    A code dies after 5 wrong guesses. Limited to 10 per minute per IP."""
    password_reset_service.reset_password(db, data)
