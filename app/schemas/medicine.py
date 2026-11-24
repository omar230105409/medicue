import uuid
from datetime import datetime
from typing import Annotated

from pydantic import BaseModel, ConfigDict, Field, model_validator

MedicineName = Annotated[str, Field(min_length=1, max_length=120)]
Notes = Annotated[str, Field(max_length=500)]
PillsPerDose = Annotated[int, Field(gt=0, le=20)]


class MedicineCreate(BaseModel):
    """Either pick a catalog item (catalog_id) or type the name, or both."""

    catalog_id: int | None = None
    name: MedicineName | None = None
    pills_amount_taken: PillsPerDose = 1
    notes: Notes | None = None

    @model_validator(mode="after")
    def name_or_catalog(self) -> "MedicineCreate":
        if self.catalog_id is None and not self.name:
            raise ValueError("Give a name, or choose the medicine from the catalog.")
        return self


class MedicineUpdate(BaseModel):
    name: MedicineName | None = None
    pills_amount_taken: PillsPerDose | None = None
    notes: Notes | None = None


class MedicineOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    catalog_id: int | None
    name: str
    pills_amount_taken: int
    notes: str | None
    is_active: bool
    archived_at: datetime | None
