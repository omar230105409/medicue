"""Time helpers: the patient's local wall time <-> UTC (plan section 6.2).

Pure functions, no database. Every datetime they return is timezone-aware UTC.

DST rules (Egypt observes DST again since 2023):
* A local time that does not exist (spring-forward gap) moves forward to the first valid local
  time after the gap, i.e. the transition instant. 00:30 on 2026-04-24 in Africa/Cairo -> 01:00
  local -> 2026-04-23T22:00Z.
* A local time that occurs twice (autumn overlap) uses the FIRST occurrence (fold=0).
  23:30 on 2026-10-29 in Africa/Cairo -> 2026-10-29T20:30Z.
"""

import re
from datetime import UTC, date, datetime, time, timedelta
from zoneinfo import ZoneInfo

_HHMM = re.compile(r"([01]\d|2[0-3]):([0-5]\d)")


def utcnow() -> datetime:
    """The single source of "now" (aware UTC). Tests monkeypatch this to time-travel."""
    return datetime.now(UTC)


def parse_hhmm(value: str) -> time:
    """Parse a strict "HH:MM" string (00:00-23:59). Raises ValueError otherwise."""
    match = _HHMM.fullmatch(value) if isinstance(value, str) else None
    if match is None:
        raise ValueError(f"invalid time {value!r}: expected HH:MM between 00:00 and 23:59")
    return time(int(match.group(1)), int(match.group(2)))


def local_to_utc(day: date, hhmm: str | time, tz_name: str) -> datetime:
    """The UTC instant of wall time `hhmm` on `day` in `tz_name` (gap -> forward, overlap -> first)."""
    wall_time = hhmm if isinstance(hhmm, time) else parse_hhmm(hhmm)
    tz = ZoneInfo(tz_name)
    wall = datetime.combine(day, wall_time.replace(tzinfo=None, fold=0))
    # fold=0 picks the first occurrence in an overlap and the pre-transition offset in a gap.
    candidate = wall.replace(tzinfo=tz).astimezone(UTC)
    if candidate.astimezone(tz).replace(tzinfo=None) == wall:
        return candidate
    # `wall` falls in a gap. With fold=0 the instant lies after the transition; with fold=1 (the
    # post-transition offset) it lies before it. Binary-search the transition between the two.
    before = wall.replace(tzinfo=tz, fold=1).astimezone(UTC)
    return _transition_instant(before, candidate, tz)


def _transition_instant(lo: datetime, hi: datetime, tz: ZoneInfo) -> datetime:
    """First instant in (lo, hi] whose UTC offset equals hi's (lo and hi have different offsets)."""
    target = hi.astimezone(tz).utcoffset()
    lo_s, hi_s = int(lo.timestamp()), int(hi.timestamp())
    while hi_s - lo_s > 1:
        mid = (lo_s + hi_s) // 2
        if datetime.fromtimestamp(mid, tz).utcoffset() == target:
            hi_s = mid
        else:
            lo_s = mid
    return datetime.fromtimestamp(hi_s, UTC)


def local_day_bounds_utc(day: date, tz_name: str) -> tuple[datetime, datetime]:
    """[local start of `day`, local start of the next day) as UTC. 23 h or 25 h on DST days."""
    return local_to_utc(day, time(0, 0), tz_name), local_to_utc(day + timedelta(days=1), time(0, 0), tz_name)


def local_today(tz_name: str, now: datetime | None = None) -> date:
    """The calendar date in `tz_name` at `now` (default: utcnow()). A naive `now` is taken as UTC."""
    now = utcnow() if now is None else now
    if now.tzinfo is None:
        now = now.replace(tzinfo=UTC)
    return now.astimezone(ZoneInfo(tz_name)).date()
