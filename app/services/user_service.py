"""Profile and reminder settings of the logged-in user."""

import logging

from sqlalchemy.orm import Session

from app.core.timeutil import utcnow
from app.models import User, UserSettings
from app.schemas.user import SettingsUpdate, UserUpdate
from app.services import dose_generation, snapshot_service

logger = logging.getLogger(__name__)


def _set_photo_consent(db: Session, user: User, consent: bool) -> None:
    if consent:
        if user.photo_consent_at is None:  # keep the original date when consent is repeated
            user.photo_consent_at = utcnow()
        return
    user.photo_consent_at = None
    snapshot_service.delete_user_snapshots(db, user.id)


def update_user(db: Session, user: User, data: UserUpdate) -> User:
    changes = data.model_dump(exclude_unset=True)
    photo_consent = changes.pop("photo_consent", None)
    if photo_consent is not None:
        _set_photo_consent(db, user, photo_consent)
    old_timezone = user.timezone
    for field, value in changes.items():
        if field in ("full_name", "timezone") and value is None:
            continue  # required columns: null means "leave as is"
        setattr(user, field, value)
    if user.timezone != old_timezone:
        # Dose times are local wall-clock times, so their UTC instants move with the timezone.
        db.flush()
        dose_generation.regenerate_for_user(db, user.id)
    db.commit()
    db.refresh(user)
    return user


def delete_user(db: Session, user: User) -> None:
    """Delete the account and all personal data (Law 151/2020). Bottles are unpaired, not deleted.

    Photos are removed from storage first (best effort); their rows go with the account.
    """
    try:
        snapshot_service.delete_user_snapshots(db, user.id)
    except Exception:
        logger.exception("deleting the photos of user %s failed", user.id)
    db.delete(user)
    db.commit()


def get_settings(db: Session, user: User) -> UserSettings:
    if user.settings is None:  # accounts created before settings rows existed
        user.settings = UserSettings()
        db.commit()
        db.refresh(user)
    return user.settings


def update_settings(db: Session, user: User, data: SettingsUpdate) -> UserSettings:
    current = get_settings(db, user)
    for field, value in data.model_dump(exclude_unset=True).items():
        if value is None and field not in ("quiet_hours_start", "quiet_hours_end"):
            continue  # non-nullable columns: null means "leave as is"
        setattr(current, field, value)
    db.commit()
    db.refresh(current)
    return current
