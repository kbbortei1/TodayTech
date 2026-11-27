"""Search queries must target the current application cycle, not a hardcoded year."""

from datetime import date

from todaytech.core.models import UserProfile
from todaytech.core.pipeline import generate_queries


def test_queries_use_current_cycle_years():
    queries = generate_queries(
        UserProfile(field_of_study="CS", skills=["Python"], opportunity_types=["hackathon"]),
        today=date(2026, 11, 27),
    )
    text = " ".join(queries)
    assert "2026 2027" in text
    assert "2025" not in text


def test_ambassador_queries_follow_the_year():
    queries = generate_queries(
        UserProfile(opportunity_types=["ambassador"]), today=date(2027, 3, 1)
    )
    assert any("2027 2028" in q for q in queries)
    assert not any("2026" in q for q in queries)
