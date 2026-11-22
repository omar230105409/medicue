import uuid
from datetime import date
from typing import Annotated

from pydantic import AfterValidator, BaseModel, ConfigDict, Field, model_validator

HHMM_PATTERN = r"^([01][0-9]|2[0-3]):[0-5][0-9]$"


def _sorted_unique(values: list) -> list:
    if len(set(values)) != len(values):
        raise ValueError("Remove the duplicate values.")
    return sorted(values)


DoseTime = Annotated[str, Field(pattern=HHMM_PATTERN, examples=["08:00"])]
Times = Annotated[list[DoseTime], Field(min_length=1, max_length=12), AfterValidator(_sorted_unique)]
Weekday = Annotated[int, Field(ge=1, le=7)]
Days = Annotated[
    list[Weekday],
    Field(min_length=1, max_length=7, description="1 = Monday ... 7 = Sunday"),
    AfterValidator(_sorted_unique),
]
EveryNDays = Annotated[int, Field(ge=1, le=30)]


class ScheduleCreate(BaseModel):
    medicine_id: uuid.UUID
    slot_id: uuid.UUID
    times: Times = Field(description='Dose times in the patient\'s timezone, "HH:MM".')
    days_of_week: Days = [1, 2, 3, 4, 5, 6, 7]
    start_date: date
    end_date: date | None = None
    every_n_days: EveryNDays = 1

    @model_validator(mode="after")
    def end_after_start(self) -> "ScheduleCreate":
        if self.end_date is not None and self.end_date < self.start_date:
            raise ValueError("end_date must be on or after start_date.")
        return self


class ScheduleUpdate(BaseModel):
    """Medicine and slot can't change: create a new schedule instead."""

    times: Times | None = None
    days_of_week: Days | None = None
    start_date: date | None = None
    end_date: date | None = None
    every_n_days: EveryNDays | None = None
    is_active: bool | None = None


class ScheduleOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    medicine_id: uuid.UUID
    slot_id: uuid.UUID
    times: list[str]
    days_of_week: list[int]
    start_date: date
    end_date: date | None
    every_n_days: int
    is_active: bool
