from datetime import date

from pydantic import BaseModel, Field

from app.schemas.dose import AdherenceCounts, MedicineAdherenceOut


class DayReportOut(AdherenceCounts):
    day: date = Field(description="Local day in the patient's timezone.")
    is_final: bool = Field(description="The day is over and no dose is pending, so the numbers won't change.")
    perfect: bool = Field(
        description="Every dose of the day was taken (on time or late), none missed, skipped or pending."
    )


class DailyReportOut(DayReportOut):
    by_medicine: list[MedicineAdherenceOut]


class WeeklyReportOut(AdherenceCounts):
    week: str = Field(description="ISO week, e.g. 2026-W48 (Monday to Sunday).")
    start_day: date = Field(description="Monday.")
    end_day: date = Field(description="Sunday.")
    perfect_days: int = Field(description="Days of the week with every dose taken.")
    previous_week_adherence_percent: float | None = Field(
        description="The week before, for 'up / down from last week'; null when it had no closed dose."
    )
    days: list[DayReportOut] = Field(description="Monday to Sunday, days without doses included.")
    by_medicine: list[MedicineAdherenceOut]


class StreakOut(BaseModel):
    current_days: int = Field(
        description="Days in a row with every dose taken. Days without doses and today (while doses "
        "are still pending) neither count nor break it."
    )
    since: date | None = Field(description="First day of the current streak; null when it is 0.")
    best_days: int = Field(description="Longest streak in the last 365 days.")
    last_missed_day: date | None = Field(
        description="Most recent day with a missed or skipped dose, within the last 365 days."
    )
    today_done: bool = Field(description="Today already counts: all of today's doses are taken.")
