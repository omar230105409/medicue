"""When does a dose count as taken, late or missed? (plan v2, decision D1)

    window_start  = scheduled_at - min(60 min, half the gap to the previous dose of the same schedule)
    on_time_until = scheduled_at + 30 min
    window_end    = scheduled_at + min(missed_after_min, half the gap to the next dose of the same schedule)

A removal at or before on_time_until counts as "taken", up to window_end as "late".
After window_end a still-pending dose becomes "missed". Pure functions, no database.
"""

from dataclasses import dataclass
from datetime import datetime, timedelta

ON_TIME = timedelta(minutes=30)
EARLY_MAX = timedelta(minutes=60)


@dataclass(frozen=True)
class DoseWindow:
    scheduled_at: datetime
    start: datetime
    on_time_until: datetime
    end: datetime

    def contains(self, moment: datetime) -> bool:
        return self.start <= moment <= self.end


def compute_window(
    scheduled_at: datetime,
    missed_after_min: int,
    previous_at: datetime | None = None,
    next_at: datetime | None = None,
) -> DoseWindow:
    early = EARLY_MAX
    if previous_at is not None:
        early = min(early, (scheduled_at - previous_at) / 2)
    late = timedelta(minutes=missed_after_min)
    if next_at is not None:
        late = min(late, (next_at - scheduled_at) / 2)
    return DoseWindow(
        scheduled_at=scheduled_at,
        start=scheduled_at - early,
        on_time_until=min(scheduled_at + ON_TIME, scheduled_at + late),
        end=scheduled_at + late,
    )


def classify_take(window: DoseWindow, taken_at: datetime) -> str | None:
    """'taken', 'late', or None when the moment is outside the window."""
    if not window.contains(taken_at):
        return None
    return "taken" if taken_at <= window.on_time_until else "late"
