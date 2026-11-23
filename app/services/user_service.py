from datetime import datetime, timedelta, timezone

from fastapi import HTTPException
from sqlmodel import Session, select

from app.config import settings
from app.core.security import hash_password, hash_token, new_token, verify_password
from app.models import RefreshToken, User, UserSettings
from app.schemas.user import UserCreate, UserLogin


def register(db: Session, data: UserCreate) -> User:
    email = data.email.lower()
    if db.exec(select(User).where(User.email == email)).first():
        raise HTTPException(409, "Email is already registered")

    user = User(
        email=email,
        password_hash=hash_password(data.password),
        full_name=data.full_name,
        timezone=data.timezone,
        phone_number=data.phone_number,
        role=1,                                  # the model has no default for role
        created_at=datetime.now(timezone.utc),   # the model's default for created_at crashes
    )
    user.settings = UserSettings()  # default settings row
    db.add(user)
    db.commit()
    db.refresh(user)
    return user


def login(db: Session, data: UserLogin) -> str:
    user = db.exec(select(User).where(User.email == data.email.lower())).first()
    if not user or not verify_password(data.password, user.password_hash):
        raise HTTPException(401, "Wrong email or password")

    token = new_token()
    db.add(RefreshToken(
        user_id=user.id,
        token_hash=hash_token(token),
        expires_at=datetime.now(timezone.utc) + timedelta(days=settings.TOKEN_EXPIRE_DAYS),
    ))
    db.commit()
    return token


def logout(db: Session, token: str) -> None:
    row = db.exec(select(RefreshToken).where(RefreshToken.token_hash == hash_token(token))).first()
    if row and row.revoked_at is None:
        row.revoked_at = datetime.now(timezone.utc)
        db.commit()