"""Lenient date parsing for the formats opportunity sources actually emit.

Handles ISO dates and datetimes, numeric dates, "December 5th, 2026",
"5 Dec 2026", dates embedded in a sentence ("Applications close 15 January
2027"), and ranges such as Devpost's "Oct 30 - Dec 04, 2026" or
"Nov 11 - 30, 2026" — for a range the *end* date is returned, since that is
the deadline.

A date is never guessed: text without a recognisable year yields ``None``.
"""

from __future__ import annotations

import re
from datetime import date, datetime
from typing import Any

_MONTHS = {
    "jan": 1,
    "feb": 2,
    "mar": 3,
    "apr": 4,
    "may": 5,
    "jun": 6,
    "jul": 7,
    "aug": 8,
    "sep": 9,
    "oct": 10,
    "nov": 11,
    "dec": 12,
}
_MONTH = (
    r"(jan(?:uary)?|feb(?:ruary)?|mar(?:ch)?|apr(?:il)?|may|june?|july?|aug(?:ust)?"
    r"|sep(?:t(?:ember)?)?|oct(?:ober)?|nov(?:ember)?|dec(?:ember)?)\.?"
)
_ORD = r"(?:st|nd|rd|th)?"

_ISO = re.compile(r"^\s*(\d{4})-(\d{1,2})-(\d{1,2})")
_YMD = re.compile(r"\b(\d{4})[/.](\d{1,2})[/.](\d{1,2})\b")
_DMY = re.compile(r"\b(\d{1,2})[/.](\d{1,2})[/.](\d{4})\b")
_MONTH_DAY = re.compile(rf"\b{_MONTH}\s+(\d{{1,2}}){_ORD}\b(?:,?\s*(\d{{4}})\b)?", re.I)
_DAY_MONTH = re.compile(rf"\b(\d{{1,2}}){_ORD}\s+(?:of\s+)?{_MONTH}(?:,?\s*(\d{{4}})\b)?", re.I)
# Range end like "30, 2026" — must be the whole fragment so "11:59 PM" is not a day.
_BARE_DAY = re.compile(rf"^\s*(\d{{1,2}}){_ORD}(?:,?\s*(\d{{4}}))?\s*$", re.I)
_RANGE_SPLIT = re.compile(r"\s+(?:-|–|—|to|until|through)\s+|(?<=\d)\s*[–—]\s*", re.I)
_EMPTY = {"", "null", "none", "n/a", "na", "tbd", "tba", "rolling", "unknown", "ongoing"}


def _month_num(token: str) -> int:
    return _MONTHS[token.lower()[:3]]


def _make(year: int | None, month: int | None, day: int | None) -> date | None:
    if year is None or month is None or day is None or not 2000 <= year <= 2100:
        return None
    try:
        return date(year, month, day)
    except ValueError:
        return None


def _parse_single(
    text: str,
    *,
    default_month: int | None = None,
    default_year: int | None = None,
) -> tuple[date | None, int | None]:
    """Parse one date expression. Returns (date, month_seen) — the month is reused by ranges."""
    if m := _ISO.match(text):
        return _make(int(m[1]), int(m[2]), int(m[3])), int(m[2])
    if m := _YMD.search(text):
        return _make(int(m[1]), int(m[2]), int(m[3])), int(m[2])
    if m := _DMY.search(text):
        first, second, full_year = int(m[1]), int(m[2]), int(m[3])
        # Day-first by default (most sources here are non-US); flip when unambiguous.
        day, month = (second, first) if second > 12 >= first else (first, second)
        return _make(full_year, month, day), month

    year: int | None
    candidates: list[tuple[int, date | None, int]] = []
    if m := _MONTH_DAY.search(text):
        month = _month_num(m[1])
        year = int(m[3]) if m[3] else default_year
        candidates.append((m.start(), _make(year, month, int(m[2])), month))
    if m := _DAY_MONTH.search(text):
        month = _month_num(m[2])
        year = int(m[3]) if m[3] else default_year
        candidates.append((m.start(), _make(year, month, int(m[1])), month))
    if candidates:
        _, parsed, month = min(candidates, key=lambda c: c[0])
        return parsed, month

    if default_month is not None and (m := _BARE_DAY.match(text)):
        year = int(m[2]) if m[2] else default_year
        return _make(year, default_month, int(m[1])), default_month
    return None, None


def _year_in(text: str) -> int | None:
    m = re.search(r"\b(20\d{2})\b", text)
    return int(m[1]) if m else None


def parse_date(value: Any) -> date | None:
    """Parse a deadline-like value into a ``date``, or ``None`` if it can't be done safely."""
    if value is None:
        return None
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    if not isinstance(value, str):
        return None

    text = " ".join(value.split())
    if text.lower().strip(" .") in _EMPTY:
        return None
    if _ISO.match(text):
        return _parse_single(text)[0]

    parts = [p for p in _RANGE_SPLIT.split(text) if p.strip()]
    if len(parts) >= 2:
        start, end = parts[0], parts[-1]
        end_year = _year_in(end)
        _, start_month = _parse_single(start, default_year=end_year or _year_in(start))
        parsed, _ = _parse_single(
            end, default_month=start_month, default_year=end_year or _year_in(start)
        )
        if parsed:
            # "Dec 28 - Jan 05" with one trailing year: the end is in that year; fine.
            return parsed

    return _parse_single(text, default_year=_year_in(text))[0]
