"""Reading a listing's own page, reusing earlier extractions, and filtering non-listings."""

from datetime import date, timedelta

import httpx
import pytest

from todaytech.collectors import platforms
from todaytech.collectors.pages import fetch_page_text, html_to_text, should_fetch
from todaytech.core.database import (
    OpportunityRow,
    get_session,
    init_db,
    upsert_opportunity,
)
from todaytech.core.llm import NotAnObjectError
from todaytech.core.models import UserProfile
from todaytech.core.pipeline import (
    _evaluate_item,
    _merge_known,
    _not_an_opportunity,
    extract_opportunity,
    needs_page_text,
    rescore_listings,
)

TODAY = date(2026, 11, 28)

PAGE = """<html><head><title>XYZ Fellowship 2027</title>
<meta name="description" content="A fully funded fellowship."></head>
<body><nav>Home | About | Login</nav><script>var tracking = 1;</script>
<main><h1>XYZ Fellowship</h1><p>Applications close on 15 January 2027.</p>
<p>Open to undergraduates in Africa.</p></main><footer>© XYZ</footer></body></html>"""


def test_html_to_text_keeps_the_content_and_drops_chrome():
    text = html_to_text(PAGE)
    assert "XYZ Fellowship 2027" in text and "fully funded" in text
    assert "15 January 2027" in text and "undergraduates in Africa" in text
    assert "tracking" not in text and "Login" not in text and "©" not in text


@pytest.mark.parametrize(
    ("url", "expected"),
    [
        ("https://example.org/fellowship", True),
        ("https://www.instagram.com/p/abc", False),
        ("https://m.facebook.com/post", False),
        ("https://linkedin.com/jobs/1", False),
        ("javascript:alert(1)", False),
        ("", False),
    ],
)
def test_should_fetch(url, expected):
    assert should_fetch(url) is expected


@pytest.fixture
def site(monkeypatch):
    monkeypatch.setattr(platforms, "_robots_cache", {})

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/robots.txt":
            return httpx.Response(404)
        if request.url.path == "/pdf":
            return httpx.Response(200, headers={"content-type": "application/pdf"}, content=b"%PDF")
        if request.url.path == "/missing":
            return httpx.Response(404)
        return httpx.Response(200, headers={"content-type": "text/html"}, text=PAGE)

    return httpx.AsyncClient(transport=httpx.MockTransport(handler))


async def test_fetch_page_text(site):
    async with site as client:
        assert "15 January 2027" in await fetch_page_text(client, "https://example.org/x")
        assert await fetch_page_text(client, "https://example.org/pdf") == ""
        assert await fetch_page_text(client, "https://example.org/missing") == ""


def test_only_undated_unstructured_items_need_their_page():
    assert needs_page_text({"title": "x", "source_url": "https://example.org/a"})
    assert not needs_page_text(
        {"title": "x", "type": "hackathon", "source_url": "https://example.org/a"}
    )
    assert not needs_page_text(
        {"title": "x", "deadline": "2027-01-15", "source_url": "https://example.org/a"}
    )
    assert not needs_page_text({"title": "x", "source_url": "https://instagram.com/p/1"})


class ListLLM:
    async def generate_json(self, prompt, *, system=""):
        raise NotAnObjectError("Expected a JSON object, got list")


async def test_roundup_pages_are_filtered_out():
    item = {"title": "74 Upcoming Student Hackathons", "source_url": "https://e.org"}
    merged, ok = await extract_opportunity(item, ListLLM(), today=TODAY)
    assert ok and merged["confidence"] == 0.0
    opp, _, _ = await _evaluate_item(item, UserProfile(), ListLLM(), TODAY)
    assert _not_an_opportunity(item, opp)
    # Structured platform items are never dropped this way.
    assert not _not_an_opportunity({**item, "type": "hackathon"}, opp)


class CountingLLM:
    def __init__(self):
        self.calls = 0

    async def generate_json(self, prompt, *, system=""):
        self.calls += 1
        return {"verdict": "Eligible", "reason": "ok"}


def _row(**kwargs) -> OpportunityRow:
    defaults = {
        "external_id": "known1",
        "title": "Known Fellowship",
        "type": "fellowship",
        "organizer": "Org",
        "deadline": TODAY + timedelta(days=30),
        "countries_allowed": '["Ghana"]',
        "source_url": "https://example.org/known",
        "confidence": 0.9,
        "extraction_ok": True,
    }
    defaults.update(kwargs)
    return OpportunityRow(**defaults)


async def test_known_listing_skips_extraction():
    llm = CountingLLM()
    row = _row()
    item = {"external_id": "known1", "title": "Known Fellowship | Some Site"}
    opp, ok, ext_id = await _evaluate_item(
        item, UserProfile(country="Kenya"), llm, TODAY, known=row
    )
    assert ok and ext_id == "known1"
    assert llm.calls == 0  # no extraction call; rules decided eligibility
    assert opp.title == "Known Fellowship"  # stored clean title kept
    assert opp.eligibility_verdict.value == "Not eligible"  # judged against the new profile


def test_structured_rescan_refreshes_known_fields():
    row = _row(deadline=TODAY + timedelta(days=5))
    merged = _merge_known(
        row, {"external_id": "known1", "type": "fellowship", "deadline": "Dec 20 - 30, 2026"}
    )
    assert merged["deadline"] == "2026-12-30"


async def test_rescore_uses_the_current_profile_without_touching_last_seen(tmp_path):
    await init_db(f"sqlite+aiosqlite:///{(tmp_path / 'db.sqlite').as_posix()}")
    async with get_session() as session:
        await upsert_opportunity(
            session,
            {
                "external_id": "r1",
                "title": "Ghana-only Grant",
                "type": "grant",
                "deadline": date.today() + timedelta(days=20),
                "countries_allowed": '["Ghana"]',
                "eligibility_verdict": "Eligible",
                "extraction_ok": True,
            },
        )
        await session.commit()
        row = (await session.execute(OpportunityRow.__table__.select())).first()
        seen_before = row.last_seen

    result = await rescore_listings(profile=UserProfile(country="Nigeria"))
    assert result == {"rescored": 1, "total": 1}

    async with get_session() as session:
        row = (await session.execute(OpportunityRow.__table__.select())).first()
    assert row.eligibility_verdict == "Not eligible"
    assert row.last_seen == seen_before


class DownLLM:
    """Every AI call fails, as when the free-tier quota is used up."""

    async def generate_json(self, prompt, *, system=""):
        raise RuntimeError("All LLM providers failed. gemini: HTTP 429")


async def test_quota_failure_keeps_the_earlier_verdict():
    row = _row(
        countries_allowed="[]",
        eligibility_text="Open to undergraduate students in any field who are 18 or older.",
        eligibility_verdict="Likely",
        eligibility_reason="Vague but fits",
    )
    item = {"external_id": "known1", "title": "Known Fellowship"}
    opp, _, _ = await _evaluate_item(
        item, UserProfile(country="Ghana"), DownLLM(), TODAY, known=row
    )
    assert opp.eligibility_verdict.value == "Likely"
    assert opp.eligibility_reason.startswith("Vague but fits (from the previous check")

    # Failing again doesn't stack the note.
    row.eligibility_reason = opp.eligibility_reason
    opp, _, _ = await _evaluate_item(
        item, UserProfile(country="Ghana"), DownLLM(), TODAY, known=row
    )
    assert opp.eligibility_reason.count("previous check") == 1


async def test_quota_failure_does_not_keep_an_old_rule_rejection():
    # Old country rule rejected "Africa" for a Ghanaian; the new rules let them in, and the
    # failed AI check must not bring the wrong rejection back.
    row = _row(
        countries_allowed='["Africa"]',
        eligibility_text="Open to African undergraduates studying any STEM subject at university.",
        eligibility_verdict="Not eligible",
        eligibility_reason="Restricted to Africa; your country/citizenship: Ghana",
    )
    opp, _, _ = await _evaluate_item(
        {"external_id": "known1", "title": "Known Fellowship"},
        UserProfile(country="Ghana"),
        DownLLM(),
        TODAY,
        known=row,
    )
    assert opp.eligibility_verdict.value == "Check"
