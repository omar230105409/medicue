from fastapi import APIRouter, Depends, Request, status
from sqlalchemy.orm import Session

from app.core.rate_limit import LOGIN_LIMIT, REGISTER_LIMIT, limiter
from app.database import get_db
from app.schemas.auth import LoginRequest, LogoutRequest, RefreshRequest, RegisterRequest, TokenResponse
from app.schemas.user import UserOut
from app.services import auth_service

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


@router.post("/refresh", response_model=TokenResponse)
def refresh(data: RefreshRequest, db: Session = Depends(get_db)):
    """Exchange a refresh token for a new pair. The old refresh token stops working."""
    return auth_service.refresh(db, data.refresh_token)


@router.post("/logout", status_code=status.HTTP_204_NO_CONTENT)
def logout(data: LogoutRequest, db: Session = Depends(get_db)):
    """Revoke the refresh token. Safe to call twice."""
    auth_service.logout(db, data.refresh_token)
