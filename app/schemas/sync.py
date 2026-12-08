import uuid
from datetime import datetime

from pydantic import BaseModel, Field

from app.schemas.dose import DoseOut
from app.schemas.medicine import MedicineOut
from app.schemas.schedule import ScheduleOut


class SyncOut(BaseModel):
    server_time: datetime = Field(description="The server's clock when the changes were read.")
    next_since: datetime = Field(
        description="Send this as `since` next time. It is a little before server_time on purpose, so a "
        "change saved during this sync isn't missed; a row may come twice, upsert it."
    )
    medicines: list[MedicineOut] = Field(
        description="Changed medicines, archived ones included (is_active=false)."
    )
    schedules: list[ScheduleOut] = Field(
        description="Changed schedules, stopped ones included (is_active=false)."
    )
    doses: list[DoseOut] = Field(description="New or changed doses.")
    deleted_dose_ids: list[uuid.UUID] = Field(
        description="Doses that no longer exist (a schedule was edited or stopped): delete them locally."
    )
