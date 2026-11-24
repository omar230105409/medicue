"""Pure table tests of the D1 window rules (no database)."""

from datetime import UTC, datetime, timedelta

import pytest

from app.services.dose_window import DoseWindow, classify_take, compute_window

AT = datetime(2026, 11, 26, 8, 0, tzinfo=UTC)


def minutes(n: float) -> timedelta:
    return timedelta(minutes=n)


@pytest.mark.parametrize(
    ("missed_after", "previous_gap", "next_gap", "early", "on_time", "late"),
    [
        # no neighbours: 60 min early, +30 on time, missed_after late
        (60, None, None, 60, 30, 60),
        (30, None, None, 60, 30, 30),
        (240, None, None, 60, 30, 240),
        # once a day: half-gap (12 h) never binds
        (240, 24 * 60, 24 * 60, 60, 30, 240),
        # 4x/day every 6 h: late capped at 3 h, early still 60
        (240, 6 * 60, 6 * 60, 60, 30, 180),
        # 4x/day in waking hours every 4 h: late capped at 2 h
        (240, 4 * 60, 4 * 60, 60, 30, 120),
        (60, 4 * 60, 4 * 60, 60, 30, 60),
        # doses 1 h apart: both edges capped at 30 min
        (60, 60, 60, 30, 30, 30),
        # tiny window: next dose 40 min later caps on_time_until at the window end (+20)
        (60, None, 40, 60, 20, 20),
        # only a previous neighbour close by
        (90, 50, None, 25, 30, 90),
    ],
)
def test_compute_window(missed_after, previous_gap, next_gap, early, on_time, late):
    previous_at = None if previous_gap is None else AT - minutes(previous_gap)
    next_at = None if next_gap is None else AT + minutes(next_gap)

    window = compute_window(AT, missed_after, previous_at, next_at)

    assert window == DoseWindow(
        scheduled_at=AT,
        start=AT - minutes(early),
        on_time_until=AT + minutes(on_time),
        end=AT + minutes(late),
    )


def test_four_times_a_day_windows_never_overlap():
    times = [AT + minutes(6 * 60 * n) for n in range(4)]
    windows = [
        compute_window(at, 240, times[i - 1] if i else None, times[i + 1] if i < 3 else None)
        for i, at in enumerate(times)
    ]
    for current, following in zip(windows, windows[1:], strict=False):
        assert current.end <= following.start


@pytest.mark.parametrize(
    ("offset", "expected"),
    [
        (-61, None),  # before the early edge
        (-60, "taken"),  # exactly the early edge
        (-1, "taken"),
        (0, "taken"),
        (30, "taken"),  # exactly on_time_until
        (31, "late"),
        (30.5, "late"),
        (60, "late"),  # exactly window_end
        (60.01, None),  # just after window_end
        (180, None),
    ],
)
def test_classify_take(offset, expected):
    window = compute_window(AT, 60)
    assert classify_take(window, AT + minutes(offset)) == expected


def test_classify_take_in_a_tiny_window_is_never_late_past_its_end():
    window = compute_window(AT, 60, next_at=AT + minutes(40))
    assert classify_take(window, AT + minutes(20)) == "taken"
    assert classify_take(window, AT + minutes(21)) is None


def test_classify_take_late_band_when_missed_after_is_long():
    window = compute_window(AT, 240, next_at=AT + minutes(6 * 60))
    assert classify_take(window, AT + minutes(179)) == "late"
    assert classify_take(window, AT + minutes(180)) == "late"
    assert classify_take(window, AT + minutes(181)) is None


def test_contains_is_inclusive():
    window = compute_window(AT, 60)
    assert window.contains(window.start)
    assert window.contains(window.end)
    assert not window.contains(window.start - timedelta(seconds=1))
    assert not window.contains(window.end + timedelta(seconds=1))
