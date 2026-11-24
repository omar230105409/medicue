import uuid

from fastapi import APIRouter, Depends, Query, status
from sqlalchemy.orm import Session

from app.core.deps import get_current_user
from app.database import get_db
from app.models import User
from app.schemas.medicine import MedicineCreate, MedicineOut, MedicineUpdate
from app.services import medicine_service

router = APIRouter(prefix="/medicines", tags=["medicines"])


@router.post("", response_model=MedicineOut, status_code=status.HTTP_201_CREATED)
def create_medicine(
    data: MedicineCreate, user: User = Depends(get_current_user), db: Session = Depends(get_db)
):
    """Add a medicine, typed by hand or picked from /catalog (the name is copied from the catalog)."""
    return medicine_service.create_medicine(db, user, data)


@router.get("", response_model=list[MedicineOut])
def list_medicines(
    include_archived: bool = Query(False, description="Also return stopped (archived) medicines."),
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    return medicine_service.list_medicines(db, user, include_archived)


@router.get("/{medicine_id}", response_model=MedicineOut)
def get_medicine(
    medicine_id: uuid.UUID, user: User = Depends(get_current_user), db: Session = Depends(get_db)
):
    return medicine_service.get_medicine(db, user, medicine_id)


@router.patch("/{medicine_id}", response_model=MedicineOut)
def update_medicine(
    medicine_id: uuid.UUID,
    data: MedicineUpdate,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    return medicine_service.update_medicine(db, user, medicine_id, data)


@router.delete("/{medicine_id}", status_code=status.HTTP_204_NO_CONTENT)
def archive_medicine(
    medicine_id: uuid.UUID, user: User = Depends(get_current_user), db: Session = Depends(get_db)
):
    """Stop the medicine: its schedules stop and it leaves its slot. Dose history is kept."""
    medicine_service.archive_medicine(db, user, medicine_id)
