"""Eligibility engine — rule-based checks first, LLM for ambiguous cases.

The engine never says "Eligible" when confidence is low; it falls back to
"Check" with a reason explaining what the user should verify.
"""

from __future__ import annotations

from datetime import date

import structlog

from todaytech.core.llm import LLMClient
from todaytech.core.models import EligibilityVerdict, Opportunity, UserProfile
from todaytech.core.regions import match_places, regions_containing

log = structlog.get_logger()


# ---------------------------------------------------------------------------
# Rule-based checks
# ---------------------------------------------------------------------------


def _check_deadline(opp: Opportunity) -> tuple[EligibilityVerdict, str] | None:
    """If the deadline has passed, not eligible."""
    if opp.deadline and opp.deadline < date.today():
        return EligibilityVerdict.NOT_ELIGIBLE, f"Deadline passed ({opp.deadline})"
    return None


def _user_countries(profile: UserProfile) -> list[str]:
    return [c for c in [profile.country, *profile.citizenship] if c and c.strip()]


def describe_user_location(profile: UserProfile) -> str:
    """E.g. "Ghana (West Africa, Sub-Saharan Africa, Africa, Commonwealth, ...)" for prompts."""
    parts = []
    for country in dict.fromkeys(_user_countries(profile)):
        regions = regions_containing(country)
        parts.append(f"{country} ({', '.join(r.title() for r in regions)})" if regions else country)
    return "; ".join(parts) or "not stated"


def _check_country(opp: Opportunity, profile: UserProfile) -> tuple[EligibilityVerdict, str] | None:
    """Check who-can-apply geography against the user's country, citizenship and region.

    A listing open to "Africa", "Sub-Saharan Africa", "the Commonwealth" or "developing
    countries" includes a Ghanaian applicant; one for "United States" only does not.
    Where the listing *is held* doesn't matter here: only who it's open to.
    """
    allowed = [c for c in opp.countries_allowed if c and c.strip()]
    if not allowed:
        return None  # No restriction stated
    user_countries = _user_countries(profile)
    if not user_countries:
        # We can't rule the user in or out — that is a "check", never a rejection.
        return EligibilityVerdict.CHECK, (
            f"Restricted to {', '.join(allowed)} — set your country in "
            "profile.yaml to check this automatically"
        )
    result = match_places(allowed, user_countries)
    if result.outcome == "in":
        return None
    if result.outcome == "unknown":
        return EligibilityVerdict.CHECK, (
            f"Open to {', '.join(allowed)} — couldn't tell whether that includes "
            f"{', '.join(dict.fromkeys(user_countries))}; check the listing"
        )
    return EligibilityVerdict.NOT_ELIGIBLE, (
        f"Only open to applicants from {', '.join(allowed)}; you're from "
        f"{', '.join(dict.fromkeys(user_countries))}"
    )


# Words a listing uses for each study level.
_LEVEL_WORDS: list[tuple[str, tuple[str, ...]]] = [
    ("phd", ("phd", "ph.d", "doctoral", "doctorate", "postdoc", "post-doc")),
    (
        "masters",
        ("master", "msc", "m.sc", "mba", "postgraduate", "graduate student",
         "graduate level", "graduate degree", "grad student"),
    ),
    ("undergraduate", ("undergrad", "bachelor", "bsc", "b.sc", "college", "university student")),
    ("high school", ("high school", "secondary school", "highschool", "k-12")),
]  # fmt: skip
_LEVEL_ORDER = [
    "high school", "self-taught", "bootcamp", "undergraduate", "masters", "phd", "graduated",
]  # fmt: skip


def _levels_in(text: str) -> set[str]:
    t = text.lower()
    found = {level for level, words in _LEVEL_WORDS if any(w in t for w in words)}
    # "Graduate" alone means postgraduate; inside "undergraduate" it doesn't.
    if "masters" not in found and "graduate" in t.replace("undergraduate", ""):
        found.add("masters")
    return found


def _check_level(opp: Opportunity, profile: UserProfile) -> tuple[EligibilityVerdict, str] | None:
    """Check the study level a listing asks for against the user's.

    Vague wording ("Student", "Beginner friendly", "All levels") passes; a listing that
    only names levels the user isn't at (e.g. "Master's", "PhD", "High school") fails.
    """
    if not opp.level_required:
        return None
    user = profile.level.lower().strip()
    required = _levels_in(opp.level_required)
    if not required or user in required or user not in _LEVEL_ORDER:
        return None
    if user == "graduated" and required <= {"undergraduate", "high school"}:
        return EligibilityVerdict.CHECK, (
            f"Asks for {opp.level_required}; you've graduated — check whether graduates qualify"
        )
    return EligibilityVerdict.NOT_ELIGIBLE, (
        f"Requires {opp.level_required}; you are {profile.level}"
    )


def _check_field(opp: Opportunity, profile: UserProfile) -> tuple[EligibilityVerdict, str] | None:
    """Check field of study requirement."""
    if not opp.field_required:
        return None
    required_lower = opp.field_required.lower()
    user_field = profile.field_of_study.lower()
    # If user's field is mentioned in the requirement, likely ok
    if user_field in required_lower or required_lower in user_field:
        return None
    # Check for broad STEM match
    stem_fields = {"computer science", "engineering", "technology", "science", "stem", "ict"}
    if any(s in required_lower for s in stem_fields) and any(s in user_field for s in stem_fields):
        return None
    return EligibilityVerdict.CHECK, (
        f"Requires '{opp.field_required}'; your field is '{profile.field_of_study}' — verify eligibility"
    )


def _check_fee(opp: Opportunity, profile: UserProfile) -> tuple[EligibilityVerdict, str] | None:
    """Check application fee."""
    if opp.cost > 0 and opp.cost > profile.max_application_fee:
        return EligibilityVerdict.NOT_ELIGIBLE, (
            f"Application fee ${opp.cost:.0f} exceeds your max ${profile.max_application_fee:.0f}"
        )
    return None


def rule_check(opp: Opportunity, profile: UserProfile) -> tuple[EligibilityVerdict, str]:
    """Run all rule-based checks.  Returns the first failing check or Eligible."""
    checks = [
        _check_deadline(opp),
        _check_country(opp, profile),
        _check_level(opp, profile),
        _check_field(opp, profile),
        _check_fee(opp, profile),
    ]

    for result in checks:
        if result is not None:
            return result

    if not _has_eligibility_info(opp):
        # Nothing was stated, so nothing was checked — don't present that as a pass.
        return (
            EligibilityVerdict.CHECK,
            "No eligibility requirements found — confirm on the listing",
        )

    return EligibilityVerdict.ELIGIBLE, "Passes all rule-based eligibility checks"


def _has_eligibility_info(opp: Opportunity) -> bool:
    return bool(
        opp.countries_allowed
        or opp.level_required
        or opp.field_required
        or opp.eligibility_text.strip()
    )


# ---------------------------------------------------------------------------
# LLM-assisted eligibility (for vague text)
# ---------------------------------------------------------------------------

# The reason given when the AI check couldn't run (quota, outage). Callers that hold an
# earlier verdict for the listing keep that instead of downgrading it to this.
LLM_UNAVAILABLE_REASON = "Could not verify eligibility — check manually"

_ELIGIBILITY_PROMPT = """You are an eligibility checker for student/early-career opportunities.

Given the opportunity details and the user profile below, decide whether this person can apply.

OPPORTUNITY:
- Title: {title}
- Eligibility text: {eligibility_text}
- Countries/regions allowed: {countries}
- Level required: {level_required}
- Field required: {field_required}
- Held at: {location} ({mode})

USER PROFILE:
- Lives in / citizen of: {user_location}
- Level: {level}, year {year}
- Field: {field_of_study}
- Skills: {skills}
- Languages: {languages}

Respond in JSON:
{{
  "verdict": "Eligible" | "Likely" | "Check" | "Not eligible",
  "reason": "one-line explanation"
}}

Rules:
- Judge who may APPLY, not where it happens. An opportunity held in another country is
  NOT a reason for "Not eligible": international applicants often qualify, and travel or
  online participation may be possible.
- A rule naming a region includes every country in it (the user's regions are listed in
  brackets above): e.g. "open to African students" includes Ghana.
- "Not eligible" only when the text clearly excludes the user: citizenship or residency
  they don't have (e.g. "US citizens or permanent residents only", "must be authorised to
  work in the US"), a level they aren't at, a clearly unrelated field, or a required
  language they don't speak.
- "Eligible" only if the user clearly meets every stated requirement.
- "Likely" if the requirements are vague but the profile fits.
- "Check" if important details are unclear or missing. Never guess.
"""


async def llm_eligibility_check(
    opp: Opportunity,
    profile: UserProfile,
    llm: LLMClient,
) -> tuple[EligibilityVerdict, str]:
    """Use LLM to assess eligibility for opportunities with vague criteria."""
    prompt = _ELIGIBILITY_PROMPT.format(
        title=opp.title,
        eligibility_text=opp.eligibility_text or "Not stated",
        countries=", ".join(opp.countries_allowed) or "Not stated",
        level_required=opp.level_required or "Not stated",
        field_required=opp.field_required or "Not stated",
        location=opp.location or "not stated",
        mode=opp.mode or "format not stated",
        user_location=describe_user_location(profile),
        level=profile.level,
        year=profile.year,
        field_of_study=profile.field_of_study,
        skills=", ".join(profile.skills[:10]),
        languages=", ".join(f"{lang.language} ({lang.level.value})" for lang in profile.languages)
        or "not stated",
    )

    try:
        data = await llm.generate_json(prompt, system="You are an eligibility assessment engine.")
        verdict_str = data.get("verdict", "Check")
        reason = data.get("reason", "Unable to determine eligibility")

        try:
            verdict = EligibilityVerdict(verdict_str)
        except ValueError:
            verdict = EligibilityVerdict.CHECK

        return verdict, reason

    except Exception as exc:
        log.warning("eligibility.llm_failed", error=str(exc))
        return EligibilityVerdict.CHECK, LLM_UNAVAILABLE_REASON


# ---------------------------------------------------------------------------
# Combined check
# ---------------------------------------------------------------------------


async def check_eligibility(
    opp: Opportunity,
    profile: UserProfile,
    llm: LLMClient,
) -> tuple[EligibilityVerdict, str]:
    """Full eligibility check: rules first, then LLM for ambiguous cases."""
    verdict, reason = rule_check(opp, profile)

    # If rules give a definitive answer, use it
    if verdict in (EligibilityVerdict.ELIGIBLE, EligibilityVerdict.NOT_ELIGIBLE):
        # If eligible by rules but has vague eligibility text, double-check
        if (
            verdict == EligibilityVerdict.ELIGIBLE
            and opp.eligibility_text
            and len(opp.eligibility_text) > 50
        ):
            llm_verdict, llm_reason = await llm_eligibility_check(opp, profile, llm)
            if llm_verdict == EligibilityVerdict.NOT_ELIGIBLE:
                return llm_verdict, llm_reason
            if llm_verdict == EligibilityVerdict.CHECK:
                return llm_verdict, llm_reason
        return verdict, reason

    # CHECK from rules — ask LLM for more nuance
    if verdict == EligibilityVerdict.CHECK and opp.eligibility_text:
        return await llm_eligibility_check(opp, profile, llm)

    return verdict, reason


# ---------------------------------------------------------------------------
# Does a listing belong in front of this user?
# ---------------------------------------------------------------------------


def _value(v: object) -> str:
    return str(getattr(v, "value", v) or "")


def hidden_reason(opp: object, profile: UserProfile | None) -> str:
    """Why a listing is kept out of the radar and digests, or "" if it fits the profile.

    Works on both :class:`Opportunity` and stored rows.  Hidden listings stay in the
    database (and can be shown on the dashboard): the checks can be wrong.
    """
    if _value(getattr(opp, "eligibility_verdict", "")) == EligibilityVerdict.NOT_ELIGIBLE.value:
        return "not eligible"
    if profile is not None and profile.opportunity_types:
        wanted = {t.lower().strip() for t in profile.opportunity_types}
        if _value(getattr(opp, "type", "")).lower() not in wanted:
            return "not a type you follow"
    return ""


def fits_profile(opp: object, profile: UserProfile | None) -> bool:
    return not hidden_reason(opp, profile)
