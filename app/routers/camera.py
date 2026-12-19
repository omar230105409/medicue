"""Bottle photos for the app: the photos behind a dose, and the file behind a local-storage photo link."""

import uuid

from fastapi import APIRouter, Depends, Query, Request, Response
from sqlalchemy.orm import Session

from app.core.deps import get_current_user
from app.database import get_db
from app.exceptions import Unauthorized
from app.models import User
from app.schemas.camera import DosePhotoOut
from app.services import snapshot_service

router = APIRouter(tags=["photos"])


@router.get(
    "/doses/{dose_id}/photos",
    response_model=list[DosePhotoOut],
    responses={404: {"description": "DOSE_NOT_FOUND: no such dose, or it is not yours."}},
)
def list_dose_photos(
    dose_id: uuid.UUID,
    request: Request,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    """Photos the bottle took around this dose, with what the camera saw in each slot, oldest first.
    Only the patient can see them (not caregivers). Each url works for a few minutes only; ask
    again for fresh links. Photos are deleted after 7 days."""
    return snapshot_service.list_dose_photos(db, user, dose_id, base_url=str(request.base_url))


@router.get(
    "/snapshots/file",
    response_class=Response,
    responses={
        200: {"content": {"image/jpeg": {}}, "description": "The JPEG."},
        401: {"description": "NOT_AUTHENTICATED (no token) or PHOTO_LINK_INVALID (forged or expired)."},
        404: {"description": "PHOTO_NOT_FOUND: deleted, or the server stores photos in Supabase."},
    },
)
def get_snapshot_file(
    token: str | None = Query(None, description="From a photo url returned by /doses/{dose_id}/photos."),
):
    """The photo behind a signed link, when photos are stored on the API server's disk (development).
    In production the links point straight at the private Supabase bucket instead."""
    if not token:
        raise Unauthorized("This photo link has no token.")
    data = snapshot_service.read_linked_file(token)
    return Response(content=data, media_type="image/jpeg", headers={"Cache-Control": "private, no-store"})
