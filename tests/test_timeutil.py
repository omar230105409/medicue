from datetime import UTC, date, datetime, time, timedelta, timezone

import pytest

from app.core import timeutil
from app.core.timeutil import local_day_bounds_utc, local_to_utc, local_today, parse_hhmm

CAIRO = "Africa/Cairo"


def utc(*args: int) -> datetime:
    return datetime(*args, tzinfo=UTC)


@pytest.mark.parametrize(
    ("value", "expected"),
    [("00:00", time(0, 0)), ("08:05", time(8, 5)), ("19:30", time(19, 30)), ("23:59", time(23, 59))],
)
def test_parse_hhmm_valid(value: str, expected: time) -> None:
    assert parse_hhmm(value) == expected


@pytest.mark.parametrize(
    "value", ["25:00", "24:00", "8:00", "08:60", "", "aa:bb", "08:00:00", " 08:00", "08:00\n", None, 800]
)
def test_parse_hhmm_invalid(value) -> None:
    with pytest.raises(ValueError):
        parse_hhmm(value)


@pytest.mark.parametrize(
    ("day", "hhmm", "tz", "expected"),
    [
        # Cairo winter (UTC+2) vs summer (UTC+3)
        (date(2026, 1, 15), "08:00", CAIRO, utc(2026, 1, 15, 6, 0)),
        (date(2026, 7, 15), "08:00", CAIRO, utc(2026, 7, 15, 5, 0)),
        (date(2026, 11, 26), "08:00", CAIRO, utc(2026, 11, 26, 6, 0)),
        # UTC user: unchanged
        (date(2026, 1, 15), "08:00", "UTC", utc(2026, 1, 15, 8, 0)),
        (date(2026, 7, 15), "23:59", "UTC", utc(2026, 7, 15, 23, 59)),
        # a time object is accepted too
        (date(2026, 1, 15), time(20, 15), CAIRO, utc(2026, 1, 15, 18, 15)),
        # spring-forward gap: 00:00-00:59 on 24 Apr does not exist -> transition instant (01:00 local)
        (date(2026, 4, 24), "00:30", CAIRO, utc(2026, 4, 23, 22, 0)),
        (date(2026, 4, 24), "00:00", CAIRO, utc(2026, 4, 23, 22, 0)),
        (date(2026, 4, 24), "00:59", CAIRO, utc(2026, 4, 23, 22, 0)),
        (date(2026, 4, 24), "01:00", CAIRO, utc(2026, 4, 23, 22, 0)),
        (date(2026, 4, 23), "23:59", CAIRO, utc(2026, 4, 23, 21, 59)),
        # autumn overlap: 23:00-23:59 on 29 Oct happens twice -> first occurrence (still UTC+3)
        (date(2026, 10, 29), "23:30", CAIRO, utc(2026, 10, 29, 20, 30)),
        (date(2026, 10, 29), "23:00", CAIRO, utc(2026, 10, 29, 20, 0)),
        (date(2026, 10, 29), "22:59", CAIRO, utc(2026, 10, 29, 19, 59)),
        # other zones with a gap at a different wall time
        (date(2026, 3, 8), "02:30", "America/New_York", utc(2026, 3, 8, 7, 0)),
        (date(2026, 3, 29), "01:30", "Europe/London", utc(2026, 3, 29, 1, 0)),
        (date(2026, 10, 25), "01:30", "Europe/London", utc(2026, 10, 25, 0, 30)),
    ],
)
def test_local_to_utc(day: date, hhmm, tz: str, expected: datetime) -> None:
    result = local_to_utc(day, hhmm, tz)
    assert result == expected
    assert result.utcoffset() == timedelta(0)


def test_local_to_utc_ignores_tzinfo_and_fold_on_time_object() -> None:
    odd = time(23, 30, tzinfo=timezone(timedelta(hours=5)), fold=1)
    assert local_to_utc(date(2026, 10, 29), odd, CAIRO) == utc(2026, 10, 29, 20, 30)


def test_local_to_utc_rejects_bad_time() -> None:
    with pytest.raises(ValueError):
        local_to_utc(date(2026, 1, 1), "8:00", CAIRO)


@pytest.mark.parametrize(
    ("day", "tz", "start", "hours"),
    [
        (date(2026, 4, 24), CAIRO, utc(2026, 4, 23, 22, 0), 23),  # spring forward
        (date(2026, 10, 29), CAIRO, utc(2026, 10, 28, 21, 0), 25),  # fall back
        (date(2026, 1, 15), CAIRO, utc(2026, 1, 14, 22, 0), 24),
        (date(2026, 7, 15), CAIRO, utc(2026, 7, 14, 21, 0), 24),
        (date(2026, 4, 23), CAIRO, utc(2026, 4, 22, 22, 0), 24),  # day before the gap
        (date(2026, 7, 15), "UTC", utc(2026, 7, 15, 0, 0), 24),
    ],
)
def test_local_day_bounds_utc(day: date, tz: str, start: datetime, hours: int) -> None:
    lo, hi = local_day_bounds_utc(day, tz)
    assert lo == start
    assert hi - lo == timedelta(hours=hours)


@pytest.mark.parametrize(
    ("now", "tz", "expected"),
    [
        (utc(2026, 11, 26, 21, 59), CAIRO, date(2026, 11, 26)),
        (utc(2026, 11, 26, 22, 0), CAIRO, date(2026, 11, 27)),  # Cairo midnight is 22:00Z in winter
        (utc(2026, 7, 15, 21, 0), CAIRO, date(2026, 7, 16)),  # 21:00Z in summer
        (utc(2026, 11, 26, 23, 0), "UTC", date(2026, 11, 26)),
        (datetime(2026, 11, 26, 22, 30), CAIRO, date(2026, 11, 27)),  # naive -> treated as UTC
    ],
)
def test_local_today(now: datetime, tz: str, expected: date) -> None:
    assert local_today(tz, now) == expected


def test_local_today_defaults_to_utcnow(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(timeutil, "utcnow", lambda: utc(2026, 4, 23, 22, 0))
    assert local_today(CAIRO) == date(2026, 4, 24)


def test_utcnow_is_aware_utc() -> None:
    before = datetime.now(UTC)
    now = timeutil.utcnow()
    assert now.utcoffset() == timedelta(0)
    assert before <= now <= datetime.now(UTC)
