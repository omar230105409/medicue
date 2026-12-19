"""Offline sync for the app (plan T2-5): GET /sync?since=."""

from fastapi import APIRouter, Depends, Query
from pydantic import AwareDatetime
from sqlalchemy.orm import Session

from app.core.deps import get_current_user
from app.database import get_db
from app.models import User
from app.routers.doses import _out
from app.schemas.sync import SyncOut
from app.services import sync_service

router = APIRouter(prefix="/sync", tags=["sync"])


@router.get("", response_model=SyncOut)
def sync(
    since: AwareDatetime = Query(
        description="next_since from the previous sync (at most 30 days ago). For the first sync, load "
        "/medicines, /schedules and /doses in full, then use the server_time of that moment minus a minute."
    ),
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    """Medicines, schedules and doses that changed since `since`, and doses that were deleted."""
    changes = sync_service.changes_since(db, user, since)
    return {**changes, "doses": _out(db, changes["doses"])}
