from fastapi import APIRouter, Depends, Query
from sqlalchemy.orm import Session

from app.core.deps import get_current_user
from app.database import get_db
from app.models import User
from app.schemas.catalog import CatalogItemOut
from app.services import catalog_service

router = APIRouter(prefix="/catalog", tags=["catalog"])


@router.get("", response_model=list[CatalogItemOut])
def search_catalog(
    q: str = Query(min_length=2, max_length=100, description="Brand or generic name; typos are fine."),
    limit: int = Query(20, ge=1, le=50),
    _: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    """Search the medicine catalog by brand or generic name, best match first."""
    return catalog_service.search_catalog(db, q, limit)


@router.get("/{item_id}", response_model=CatalogItemOut)
def get_catalog_item(item_id: int, _: User = Depends(get_current_user), db: Session = Depends(get_db)):
    return catalog_service.get_catalog_item(db, item_id)
