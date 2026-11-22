from fastapi import APIRouter, Depends, status
from sqlalchemy.orm import Session

from app.core.deps import get_current_user
from app.database import get_db
from app.models import User
from app.schemas.user import SettingsOut, SettingsUpdate, UserOut, UserUpdate
from app.services import user_service

router = APIRouter(prefix="/users", tags=["users"])


@router.get("/me", response_model=UserOut)
def get_me(user: User = Depends(get_current_user)):
    return user


@router.patch("/me", response_model=UserOut)
def update_me(data: UserUpdate, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    """Change name, timezone or phone number."""
    return user_service.update_user(db, user, data)


@router.delete("/me", status_code=status.HTTP_204_NO_CONTENT)
def delete_me(user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    """Delete the account and all of its data. This cannot be undone."""
    user_service.delete_user(db, user)


@router.get("/me/settings", response_model=SettingsOut)
def get_my_settings(user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    return user_service.get_settings(db, user)


@router.put("/me/settings", response_model=SettingsOut)
def update_my_settings(
    data: SettingsUpdate, user: User = Depends(get_current_user), db: Session = Depends(get_db)
):
    """Snooze, missed-dose delay, low-supply limit, buzzer, LED colour and quiet hours.

    Send only the fields that change.
    """
    return user_service.update_settings(db, user, data)
