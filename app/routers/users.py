from fastapi import APIRouter, Depends, Path, Request, status
from sqlalchemy.orm import Session

from app.core.deps import get_current_user
from app.core.rate_limit import PUSH_TEST_LIMIT, PUSH_TOKEN_LIMIT, limiter, user_key
from app.database import get_db
from app.exceptions import AppError
from app.models import User
from app.schemas.push import TOKEN_PATTERN, PushTestOut, PushTokenIn
from app.schemas.user import SettingsOut, SettingsUpdate, UserOut, UserUpdate
from app.services import push_sender, push_service, user_service

router = APIRouter(prefix="/users", tags=["users"])


class PushNotConfigured(AppError):
    status_code = 503
    code = "PUSH_NOT_CONFIGURED"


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


# ---------------------------------------------------------------- push notifications (docs/PUSH.md)


@router.post("/me/push-tokens", status_code=status.HTTP_204_NO_CONTENT)
@limiter.limit(PUSH_TOKEN_LIMIT, key_func=user_key)
def register_push_token(
    request: Request,
    body: PushTokenIn,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    """Register this phone for push notifications (missed doses, caregiver alerts, ...).

    Call it after every login and whenever Firebase gives the app a new token. Safe to repeat. If another
    account registered the same phone before, the phone now belongs to this account. At most 10 phones per
    account are kept (the least recently registered are dropped).
    """
    push_service.register_token(db, user.id, body.token, body.platform)
    db.commit()


@router.delete("/me/push-tokens/{token}", status_code=status.HTTP_204_NO_CONTENT)
@limiter.limit(PUSH_TOKEN_LIMIT, key_func=user_key)
def unregister_push_token(
    request: Request,
    token: str = Path(pattern=TOKEN_PATTERN),
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    """Stop push notifications on this phone. Call it before logging out. Always 204, even if the phone
    was not registered, so a retried logout never fails."""
    push_service.unregister_token(db, user.id, token)
    db.commit()


@router.post(
    "/me/push-test",
    response_model=PushTestOut,
    responses={503: {"description": "PUSH_NOT_CONFIGURED: the server has no working Firebase credentials."}},
)
@limiter.limit(PUSH_TEST_LIMIT, key_func=user_key)
def send_push_test(request: Request, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    """Send a test push to every phone of this account right now (nothing is added to the feed).
    Use it to check the Firebase setup. Limited to 5 per minute per account."""
    try:
        result = push_service.send_test(db, user, push_sender.get_sender())
    except push_sender.PushConfigError as exc:
        raise PushNotConfigured("Push notifications are not set up on the server.") from exc
    db.commit()
    return result
