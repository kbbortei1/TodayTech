"""Tests for profile loading quirks."""

from todaytech.core.models import UserProfile
from todaytech.core.pipeline import generate_queries


def test_example_placeholders_are_treated_as_unset():
    profile = UserProfile(
        country="Your Country", citizenship=["Your Citizenship"], university="Your University"
    )
    assert profile.country == ""
    assert profile.citizenship == []
    assert profile.placeholder_fields == ["country", "university"]
    assert not any("Your Country" in q for q in generate_queries(profile))


def test_real_values_are_kept():
    profile = UserProfile(country="Ghana", citizenship=["Ghana"], university="KNUST")
    assert profile.country == "Ghana"
    assert profile.citizenship == ["Ghana"]
    assert profile.placeholder_fields == []
