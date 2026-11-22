import hashlib
import secrets
from datetime import datetime, timezone

from pwdlib import PasswordHash
from fastapi import Depends, HTTPException
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from sqlmodel import Session, select

from app.database import get_db
from app.models import RefreshToken, User

bearer = HTTPBearer()
password_hash = PasswordHash.recommended()

def hash_password(password: str) -> str:
    return password_hash.hash(password)


def verify_password(password: str, hashed_password: str) -> bool:
    return password_hash.verify(password, hashed_password)

def new_token() -> str:
    return secrets.token_urlsafe(32)


def hash_token(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def get_current_user(
    cred: HTTPAuthorizationCredentials = Depends(bearer),
    db: Session = Depends(get_db),
) -> User:
    row = db.exec(select(RefreshToken).where(RefreshToken.token_hash == hash_token(cred.credentials))).first()
    if not row or row.revoked_at or row.expires_at < datetime.now(timezone.utc):
        raise HTTPException(401, "Not logged in")
    return row.user