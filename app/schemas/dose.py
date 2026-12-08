import uuid
from datetime import date, datetime

from pydantic import BaseModel, Field

from app.constants import DoseSource, DoseStatus, VerifiedBy
from app.models import DoseLog
from app.services.dose_window import DoseWindow


class DoseOut(BaseModel):
    id: uuid.UUID
    schedule_id: uuid.UUID
    medicine_id: uuid.UUID
    medicine_name: str
    slot_number: int
    scheduled_at: datetime
    window_end: datetime = Field(description="After this moment a pending dose becomes missed.")
    taken_at: datetime | None
    status: DoseStatus
    source: DoseSource | None
    verified_by: VerifiedBy | None = Field(
        description="What confirmed the take: camera (the bottle saw the pills leave), device (the drawer or "
        "lid opened in the dose window), app (the patient) or auto."
    )
    confidence: float | None = Field(
        description="0..1, how sure the camera was. Null unless verified_by=camera."
    )
    needs_confirmation: bool = Field(
        description="The bottle isn't sure this dose was taken: ask the patient (POST /doses/{id}/confirm)."
    )

    @classmethod
    def from_dose(cls, dose: DoseLog, window: DoseWindow) -> "DoseOut":
        """Build from a dose with schedule/medicine/slot loaded and its window
        (dose_service.windows_for computes many windows in one query)."""
        schedule = dose.schedule
        return cls(
            id=dose.id,
            schedule_id=dose.schedule_id,
            medicine_id=schedule.medicine_id,
            medicine_name=schedule.medicine.name,
            slot_number=schedule.slot.slot_number,
            scheduled_at=dose.scheduled_at,
            window_end=window.end,
            taken_at=dose.taken_at,
            status=dose.status,
            source=dose.source,
            verified_by=dose.verified_by,
            confidence=dose.confidence,
            needs_confirmation=bool(dose.needs_confirmation),  # None on a row not yet reloaded
        )


class DoseConfirmIn(BaseModel):
    taken: bool = Field(description="true: I took it. false: I didn't (the dose is open again, or missed).")


class AdherenceCounts(BaseModel):
    taken: int
    late: int
    missed: int
    skipped: int
    pending: int = Field(description="Not yet due or still inside its window; not counted in total.")
    total: int = Field(description="taken + late + missed + skipped.")
    adherence_percent: float | None = Field(description="(taken + late) / total x 100; null when total is 0.")
    on_time_percent: float | None = Field(description="taken / total x 100; null when total is 0.")


class MedicineAdherenceOut(AdherenceCounts):
    medicine_id: uuid.UUID
    medicine_name: str


class AdherenceOut(AdherenceCounts):
    start_day: date = Field(description="First local day of the range (patient's timezone).")
    end_day: date = Field(description="Last local day of the range, inclusive.")
    by_medicine: list[MedicineAdherenceOut]
