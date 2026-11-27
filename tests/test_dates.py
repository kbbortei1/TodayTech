"""Tests for lenient deadline parsing."""

from datetime import date, datetime

import pytest

from todaytech.core.dates import parse_date


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        # ISO and datetimes
        ("2026-12-05", date(2026, 12, 5)),
        ("2026-12-05T23:59:00Z", date(2026, 12, 5)),
        ("2026-12-05T23:59:00+05:30", date(2026, 12, 5)),
        ("2026-12-05 23:59:00", date(2026, 12, 5)),
        # Devpost submission_period_dates (live samples, 2026-11-27)
        ("Oct 30 - Dec 04, 2026", date(2026, 12, 4)),
        ("Oct 27 - Dec 22, 2026", date(2026, 12, 22)),
        ("Nov 11 - 30, 2026", date(2026, 11, 30)),
        ("Dec 28, 2026 - Jan 05, 2027", date(2027, 1, 5)),
        # Prose formats
        ("December 5, 2026", date(2026, 12, 5)),
        ("Dec 5th, 2026", date(2026, 12, 5)),
        ("5 December 2026", date(2026, 12, 5)),
        ("5th of Sept 2026", date(2026, 9, 5)),
        ("Applications close on 15 January 2027.", date(2027, 1, 15)),
        ("Deadline: March 1, 2027 at 11:59 PM GMT", date(2027, 3, 1)),
        ("December 5, 2026 - 11:59 PM", date(2026, 12, 5)),
        # Numeric
        ("05/12/2026", date(2026, 12, 5)),  # day-first
        ("12/25/2026", date(2026, 12, 25)),  # unambiguous month-first
        ("2026/12/05", date(2026, 12, 5)),
    ],
)
def test_parses_known_formats(raw, expected):
    assert parse_date(raw) == expected


@pytest.mark.parametrize(
    "raw",
    ["", "   ", None, "null", "TBD", "Rolling", "Open enrollment", "December 5", "Nov 11 - 30", 42],
)
def test_returns_none_rather_than_guessing(raw):
    assert parse_date(raw) is None


def test_rejects_impossible_dates():
    assert parse_date("2026-02-30") is None
    assert parse_date("February 30, 2026") is None


def test_passes_through_date_objects():
    assert parse_date(date(2026, 1, 2)) == date(2026, 1, 2)
    assert parse_date(datetime(2026, 1, 2, 10, 30)) == date(2026, 1, 2)
