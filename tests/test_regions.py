"""Region-aware "who can apply" matching and the eligibility rules built on it."""

import pytest

from todaytech.core.eligibility import (
    _check_country,
    _check_level,
    describe_user_location,
    fits_profile,
    hidden_reason,
    rule_check,
)
from todaytech.core.models import EligibilityVerdict, Opportunity, UserProfile
from todaytech.core.regions import in_regions, match_places, regions_containing

GHANA = ["Ghana"]


@pytest.mark.parametrize(
    "allowed",
    [
        ["Africa"],
        ["African students"],
        ["Sub-Saharan Africa"],
        ["West Africa"],
        ["Commonwealth countries"],
        ["Global South"],
        ["low- and middle-income countries"],
        ["EMEA"],
        ["Ghana"],
        ["Ghanaian students"],
        ["Students worldwide"],
        ["Open to international applicants"],
        ["Nigeria", "Ghana", "Kenya"],
        ["United States", "Africa"],
    ],
)
def test_places_that_include_a_ghanaian(allowed):
    assert match_places(allowed, GHANA).outcome == "in"


@pytest.mark.parametrize(
    "allowed",
    [
        ["United States"],
        ["USA", "Canada"],
        ["US citizens only"],
        ["European Union"],
        ["Residents of Kenya"],
        ["North Africa"],
        ["India"],
    ],
)
def test_places_that_exclude_a_ghanaian(allowed):
    assert match_places(allowed, GHANA).outcome == "out"


def test_unreadable_places_are_unknown_not_rejections():
    assert match_places(["Atlantis"], GHANA).outcome == "unknown"
    assert match_places(["United States", "Atlantis"], GHANA).outcome == "unknown"


def test_citizenship_counts_as_well_as_residence():
    assert match_places(["United Kingdom"], ["Ghana", "British"]).outcome == "in"


def test_regions_containing_ghana():
    regions = regions_containing("Ghana")
    assert regions[0] == "west africa"
    assert {"africa", "sub-saharan africa", "commonwealth", "developing countries"} <= set(regions)


def test_in_regions_reads_locations():
    assert in_regions("Accra, Ghana", ["Africa"])
    assert in_regions("Kigali, Rwanda", ["Global", "Africa"])
    assert not in_regions("Sunnyvale, California, United States", ["Global", "Africa"])
    assert not in_regions("Accra, Ghana", ["Global"])  # "Global" names no place


# ---------------------------------------------------------------------------
# Eligibility rules
# ---------------------------------------------------------------------------


def _profile(**kw) -> UserProfile:
    return UserProfile(
        **{"country": "Ghana", "level": "undergraduate", "field_of_study": "CS", **kw}
    )


def _opp(**kw) -> Opportunity:
    return Opportunity(**{"title": "Test", **kw})


def test_region_restricted_listing_is_open_to_ghana():
    assert _check_country(_opp(countries_allowed=["Sub-Saharan Africa"]), _profile()) is None


def test_us_only_listing_is_not_eligible_from_ghana():
    verdict, reason = _check_country(_opp(countries_allowed=["United States"]), _profile())
    assert verdict == EligibilityVerdict.NOT_ELIGIBLE
    assert "Ghana" in reason


def test_unclear_place_is_a_check():
    verdict, _ = _check_country(_opp(countries_allowed=["Atlantis"]), _profile())
    assert verdict == EligibilityVerdict.CHECK


def test_listing_abroad_without_restrictions_is_not_rejected():
    opp = _opp(location="Sunnyvale, California", mode="in-person", level_required="Undergraduate")
    verdict, _ = rule_check(opp, _profile())
    assert verdict == EligibilityVerdict.ELIGIBLE


@pytest.mark.parametrize(
    ("required", "ok"),
    [
        ("Undergraduate", True),
        ("Undergraduate / Graduate", True),
        ("Bachelor's students", True),
        ("Student", True),
        ("Beginner Friendly", True),
        ("All levels", True),
        ("College Students", True),
        ("Master's degree", False),
        ("Graduate", False),
        ("PhD candidates", False),
        ("High School", False),
    ],
)
def test_level_wording(required, ok):
    result = _check_level(_opp(level_required=required), _profile())
    assert (result is None) is ok, (required, result)


def test_user_location_lists_regions_for_the_llm():
    text = describe_user_location(_profile(citizenship=["Ghana"]))
    assert text.startswith("Ghana (West Africa")
    assert "Commonwealth" in text and text.count("Ghana (") == 1


def test_hidden_reason():
    profile = _profile(opportunity_types=["hackathon", "scholarship"])
    ok = _opp(type="hackathon", eligibility_verdict=EligibilityVerdict.ELIGIBLE)
    assert fits_profile(ok, profile)
    assert hidden_reason(_opp(type="grant"), profile) == "not a type you follow"
    ne = _opp(type="hackathon", eligibility_verdict=EligibilityVerdict.NOT_ELIGIBLE)
    assert hidden_reason(ne, profile) == "not eligible"
    assert hidden_reason(_opp(type="grant"), None) == ""


async def test_llm_check_is_told_regions_languages_and_location():
    from todaytech.core.eligibility import llm_eligibility_check
    from todaytech.core.models import LanguageEntry

    seen: dict[str, str] = {}

    class FakeLLM:
        async def generate_json(self, prompt, system=""):
            seen["prompt"] = prompt
            return {"verdict": "Likely", "reason": "Open to international students"}

    profile = _profile(languages=[LanguageEntry(language="French", level="intermediate")])
    opp = _opp(eligibility_text="Open to students worldwide.", location="Paris", mode="in-person")
    verdict, _ = await llm_eligibility_check(opp, profile, FakeLLM())
    assert verdict == EligibilityVerdict.LIKELY
    prompt = seen["prompt"]
    assert "Ghana (West Africa" in prompt
    assert "French (intermediate)" in prompt
    assert "Paris (in-person)" in prompt
    assert "NOT a reason" in prompt
