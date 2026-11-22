from fastapi import APIRouter, Depends
from fastapi.security import HTTPAuthorizationCredentials
from sqlmodel import Session

from app.core.security import bearer, get_current_user
from app.database import get_db
from app.models import User
from app.schemas.user import TokenOut, UserCreate, UserLogin, UserOut
from app.services import user_service

router = APIRouter(prefix="/users", tags=["users"])


@router.post("/register", response_model=UserOut, status_code=201)
def register(data: UserCreate, db: Session = Depends(get_db)):
    return user_service.register(db, data)


@router.post("/login", response_model=TokenOut)
def login(data: UserLogin, db: Session = Depends(get_db)):
    return TokenOut(access_token=user_service.login(db, data))


@router.post("/logout", status_code=204)
def logout(cred: HTTPAuthorizationCredentials = Depends(bearer), db: Session = Depends(get_db)):
    user_service.logout(db, cred.credentials)


@router.get("/me", response_model=UserOut)
def me(user: User = Depends(get_current_user)):
    return user