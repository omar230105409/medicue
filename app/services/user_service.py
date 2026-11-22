"""Profile and reminder settings of the logged-in user."""

from sqlalchemy.orm import Session

from app.models import User, UserSettings
from app.schemas.user import SettingsUpdate, UserUpdate
from app.services import dose_generation


def update_user(db: Session, user: User, data: UserUpdate) -> User:
    changes = data.model_dump(exclude_unset=True)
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
    """Delete the account and all personal data (Law 151/2020). Bottles are unpaired, not deleted."""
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
