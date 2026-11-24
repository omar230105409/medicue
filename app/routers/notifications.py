from datetime import datetime

from fastapi import APIRouter, Depends, Path, Query
from sqlalchemy.orm import Session

from app.core.deps import get_current_user
from app.database import get_db
from app.models import User
from app.schemas.notification import MarkAllReadOut, NotificationOut, UnreadCountOut
from app.services import notification_service

router = APIRouter(prefix="/notifications", tags=["notifications"])


@router.get("", response_model=list[NotificationOut])
def list_notifications(
    unread_only: bool = Query(False, description="Only notifications not read yet."),
    limit: int = Query(50, ge=1, le=100),
    before: datetime | None = Query(
        None, description="Cursor: created_at of the last item of the previous page (exclusive)."
    ),
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    """The current user's notifications, newest first."""
    return notification_service.list_notifications(
        db, user.id, unread_only=unread_only, limit=limit, before=before
    )


@router.get("/unread-count", response_model=UnreadCountOut)
def unread_count(user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    return UnreadCountOut(unread=notification_service.unread_count(db, user.id))


@router.post("/read-all", response_model=MarkAllReadOut)
def read_all(user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    """Mark every unread notification read."""
    marked = notification_service.mark_all_read(db, user.id)
    db.commit()
    return MarkAllReadOut(marked=marked)


@router.post("/{notification_id}/read", response_model=NotificationOut)
def read_one(
    notification_id: str = Path(description="The notification id; it contains ':' (e.g. dose_missed:<id>)."),
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    """Mark one notification read (idempotent: an already-read one keeps its read_at)."""
    notification = notification_service.mark_read(db, user.id, notification_id)
    db.commit()
    return notification
