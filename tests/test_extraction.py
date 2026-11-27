"""Tests for LLM extraction, merge rules, and how extraction failures are judged."""

from datetime import date
from types import SimpleNamespace

import httpx

from todaytech.core.llm import LLMClient
from todaytech.core.models import EligibilityVerdict, UserProfile
from todaytech.core.pipeline import (
    _degraded_reason,
    _dict_to_opportunity,
    _evaluate_item,
    assign_search_queries,
    extract_opportunity,
)

TODAY = date(2026, 11, 27)


class FakeLLM:
    """Stands in for LLMClient: returns a canned JSON object or raises."""

    def __init__(self, payload=None, error: Exception | None = None):
        self.payload = payload or {}
        self.error = error
        self.prompts: list[str] = []

    async def generate_json(self, prompt, *, system=""):
        self.prompts.append(prompt)
        if self.error:
            raise self.error
        return dict(self.payload)


def _profile() -> UserProfile:
    return UserProfile(country="Ghana", level="undergraduate", field_of_study="Computer Science")


# ── Prompt and merge ───────────────────────────────────────────────────────


async def test_prompt_includes_todays_date():
    llm = FakeLLM({"title": "X"})
    await extract_opportunity({"title": "X", "raw_text": "..."}, llm, today=TODAY)
    assert "TODAY'S DATE: 2026-11-27" in llm.prompts[0]


async def test_platform_fields_win_over_llm():
    item = {
        "title": "Devpost Hack",
        "type": "hackathon",
        "organizer": "Real Org",
        "deadline": "Oct 30 - Dec 04, 2026",
    }
    llm = FakeLLM({"organizer": "Guessed Org", "deadline": "2026-12-31", "reward": "$1k"})
    merged, ok = await extract_opportunity(item, llm, today=TODAY)
    assert ok
    assert merged["organizer"] == "Real Org"
    assert merged["deadline"] == "2026-12-04"  # parsed from the platform range, not the LLM
    assert merged["reward"] == "$1k"  # empty on the platform side, so the LLM fills it
    assert merged["title"] == "Devpost Hack"


async def test_llm_fills_deadline_when_platform_value_unparseable():
    item = {"title": "Hack", "type": "hackathon", "deadline": "Coming soon"}
    merged, _ = await extract_opportunity(item, FakeLLM({"deadline": "2027-01-10"}), today=TODAY)
    assert merged["deadline"] == "2027-01-10"


async def test_search_result_title_is_cleaned_by_llm():
    item = {"title": "Apply now: XYZ Fellowship | Opportunity Desk", "source_name": "tavily"}
    merged, _ = await extract_opportunity(item, FakeLLM({"title": "XYZ Fellowship"}), today=TODAY)
    assert merged["title"] == "XYZ Fellowship"


async def test_extraction_failure_reports_not_ok():
    item = {"title": "Something"}
    merged, ok = await extract_opportunity(item, FakeLLM(error=RuntimeError("404")), today=TODAY)
    assert not ok
    assert merged["title"] == "Something"


def test_null_fields_do_not_crash_conversion():
    # Devpost returns null for fields it no longer fills (e.g. "tagline").
    opp = _dict_to_opportunity(
        {"title": "Hack", "raw_text": None, "organizer": None, "reward": None, "cost": None}
    )
    assert opp.raw_text == ""
    assert opp.organizer == ""
    assert opp.cost == 0


# ── Verdicts ───────────────────────────────────────────────────────────────


async def test_failed_extraction_is_never_eligible():
    llm = FakeLLM(error=RuntimeError("All LLM providers failed"))
    opp, ok, _ = await _evaluate_item({"title": "Mystery listing"}, _profile(), llm, TODAY)
    assert not ok
    assert opp.eligibility_verdict == EligibilityVerdict.CHECK


async def test_llm_flagged_past_cycle_is_not_eligible():
    llm = FakeLLM({"title": "Old Fellowship 2024", "expired": True})
    opp, ok, _ = await _evaluate_item({"title": "Old Fellowship 2024"}, _profile(), llm, TODAY)
    assert ok
    assert opp.eligibility_verdict == EligibilityVerdict.NOT_ELIGIBLE


# ── Scan health and search budget ─────────────────────────────────────────


def _status_error(status: int) -> httpx.HTTPStatusError:
    request = httpx.Request("POST", "https://example.invalid")
    return httpx.HTTPStatusError(
        "err", request=request, response=httpx.Response(status, request=request)
    )


async def test_scan_is_degraded_when_every_provider_is_dead(monkeypatch):
    client = LLMClient(gemini_api_key="k", ollama_base_url="")

    async def fake_dispatch(self, name, key, prompt, system, json_mode):
        raise _status_error(404)

    monkeypatch.setattr(LLMClient, "_dispatch", fake_dispatch)
    try:
        await client.generate("p")
    except RuntimeError:
        pass
    assert "unavailable" in _degraded_reason(client, extraction_failed=1, total=1)
    assert _degraded_reason(LLMClient(), extraction_failed=0, total=10) == ""


def test_search_queries_are_split_across_providers():
    from todaytech.collectors.search import SerperCollector, TavilyCollector

    settings = SimpleNamespace()
    tavily, serper = TavilyCollector("tavily", settings), SerperCollector("serper", settings)
    other = SimpleNamespace(name="devpost")
    plan = assign_search_queries([tavily, other, serper], ["q1", "q2", "q3"])
    assert plan == {"tavily": ["q1", "q3"], "serper": ["q2"]}  # each query sent once
    assert "devpost" not in plan
