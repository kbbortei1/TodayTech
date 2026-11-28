"""Tests for the TodayTech Web Dashboard REST APIs."""

from __future__ import annotations

from datetime import date, timedelta
from typing import Any

import pytest
from httpx import ASGITransport, AsyncClient

from todaytech.core.database import get_session, init_db, upsert_opportunity
from todaytech.core.models import UserProfile
from todaytech.web import app as web_app
from todaytech.web.app import create_app


def _sample_rows() -> list[dict[str, Any]]:
    """Test-only listings. (The app itself no longer seeds anything.)"""
    today = date.today()

    def row(ext_id: str, title: str, type_: str, days: int | None, **extra: Any) -> dict:
        return {
            "external_id": ext_id,
            "title": title,
            "type": type_,
            "organizer": extra.pop("organizer", "Test Org"),
            "deadline": today + timedelta(days=days) if days is not None else None,
            "fit_score": extra.pop("fit_score", 70),
            "eligibility_verdict": extra.pop("verdict", "Eligible"),
            "source_name": extra.pop("source_name", "test-fixture"),
            **extra,
        }

    return [
        row("t-gsoc", "Google Summer of Code Test Mentee Program", "fellowship", 45, mode="Online"),
        row("t-hack", "Test AI Hackathon", "hackathon", 2, fit_score=90, mode="in person"),
        row("t-grant", "Test Open Source Grant", "grant", 6),
        row(
            "t-amb",
            "Test Campus Experts Student Ambassador Program",
            "ambassador",
            None,
            extraction_ok=False,
            source_name="rss:Opportunity Desk",
        ),
        row("t-old", "Closed Test Scholarship", "scholarship", -5, fit_score=99),
        row("t-ne", "Restricted Test Fellowship", "fellowship", 10, verdict="Not eligible"),
    ]


TEST_PROFILE = UserProfile(
    country="Ghana",
    level="undergraduate",
    opportunity_types=["hackathon", "fellowship", "grant", "ambassador", "scholarship"],
)


@pytest.fixture(autouse=True)
def test_profile(monkeypatch):
    """Never read the developer's real profile.yaml in tests."""
    holder = {"profile": TEST_PROFILE}
    monkeypatch.setattr(web_app, "_current_profile", lambda: holder["profile"])
    return holder


@pytest.fixture(autouse=True)
async def setup_test_db(tmp_path):
    await init_db(f"sqlite+aiosqlite:///{(tmp_path / 'test.db').as_posix()}")
    async with get_session() as session:
        for item in _sample_rows():
            await upsert_opportunity(session, item)
        await session.commit()
        from todaytech.core.database import refresh_lifecycle

        await refresh_lifecycle(session)
        await session.commit()
    web_app.scan_state.update(running=False, result=None)


@pytest.fixture
async def client():
    transport = ASGITransport(app=create_app())
    async with AsyncClient(transport=transport, base_url="http://test") as c:
        yield c


async def _ids(client: AsyncClient, **params: Any) -> list[str]:
    res = await client.get("/api/opportunities", params=params)
    assert res.status_code == 200
    return [item["id"] for item in res.json()]


async def test_api_stats(client):
    data = (await client.get("/api/stats")).json()
    assert data["total_opportunities"] == 4  # not the expired one, nor the not-eligible one
    assert data["hidden_by_profile"] == 1
    assert data["closing_soon_count"] == 2
    assert "last_scan" in data and "scan_running" in data


async def test_radar_hides_expired_listings(client):
    radar = await _ids(client, status="radar")
    assert "t-old" not in radar
    assert "t-old" in await _ids(client, status="all")


async def test_timeframes_never_include_past_deadlines(client):
    assert set(await _ids(client, status="radar", timeframe="day")) == {"t-hack"}
    assert set(await _ids(client, status="radar", timeframe="week")) == {"t-hack", "t-grant"}
    month = await _ids(client, status="radar", timeframe="month")
    assert "t-old" not in month and "t-amb" not in month  # no deadline → not "closing"


async def test_saved_listing_stays_in_pipeline_after_it_closes(client):
    await client.post("/api/opportunity/t-old/state", json={"status": "saved"})
    assert "t-old" in await _ids(client, status="pipeline")
    detail = (await client.get("/api/opportunity/t-old")).json()
    assert detail["listing_status"] == "expired"


async def test_save_and_unsave_workflow(client):
    res = await client.post("/api/opportunity/t-gsoc/state", json={"status": "saved"})
    assert res.json()["status"] == "saved"
    assert "t-gsoc" in await _ids(client, status="pipeline")
    await client.post("/api/opportunity/t-gsoc/state", json={"status": "radar"})
    assert "t-gsoc" not in await _ids(client, status="saved")


async def test_search_query(client):
    async def search(q: str) -> list[str]:
        res = await client.get("/api/opportunities", params={"status": "all", "query": q})
        return [item["title"] for item in res.json()]

    assert any("Google Summer of Code" in t for t in await search("GOOGLE"))
    assert any("Google Summer of Code" in t for t in await search("google code"))
    assert any("Hackathon" in t for t in await search("hackathon"))
    assert await search("google zzz-no-such-term") == []
    assert any("Campus Experts" in t for t in await search("campus ambassador"))


async def test_ambassador_type_filter(client):
    res = await client.get("/api/opportunities", params={"status": "all", "type": "ambassador"})
    items = res.json()
    assert items and all(item["type"] == "ambassador" for item in items)


async def test_api_digest(client):
    for timeframe in ("day", "week", "month"):
        data = (await client.get(f"/api/digest?timeframe={timeframe}")).json()
        assert data["timeframe"] == timeframe
        hot = [i["id"] for i in data["hot_picks"]]
        closing = [i["id"] for i in data["closing_soon"]]
        assert "t-old" not in hot + closing  # expired
        assert "t-ne" not in hot  # not eligible is never a "hot pick"
        assert "Closed Test Scholarship" not in data["digest_markdown"]


async def test_scan_runs_one_at_a_time(client, monkeypatch):
    started: list[bool] = []

    async def fake_run_scan(**kwargs):
        started.append(True)
        kwargs["progress"]("evaluating", 3, 10)
        return {"items_found": 10, "items_new": 2, "degraded": False}

    monkeypatch.setattr(web_app, "run_scan", fake_run_scan)

    web_app.scan_state["running"] = True  # pretend one is in flight
    assert (await client.post("/api/scan")).status_code == 409
    web_app.scan_state["running"] = False

    assert (await client.post("/api/scan")).status_code == 200
    status = (await client.get("/api/scan/status")).json()
    assert started == [True]
    assert status["running"] is False and status["result"]["items_new"] == 2


async def test_sorting_and_paging(client):
    res = await client.get("/api/opportunities", params={"sort": "deadline", "limit": 2})
    assert [i["id"] for i in res.json()] == ["t-hack", "t-grant"]
    assert res.headers["x-total-count"] == "4"
    page2 = await client.get(
        "/api/opportunities", params={"sort": "deadline", "limit": 2, "offset": 1}
    )
    assert [i["id"] for i in page2.json()] == ["t-grant", "t-gsoc"]
    last = await client.get("/api/opportunities", params={"sort": "deadline", "offset": 3})
    assert [i["id"] for i in last.json()] == ["t-amb"]  # no deadline sorts last


async def test_sidebar_filters(client):
    assert await _ids(client, verdict="eligible,likely") == ["t-hack", "t-gsoc", "t-grant", "t-amb"]
    assert await _ids(client, mode="in-person") == ["t-hack"]
    assert await _ids(client, mode="online") == ["t-gsoc"]
    assert "t-amb" not in await _ids(client, hide_unverified="true")
    assert await _ids(client, source="Opportunity Desk") == ["t-amb"]
    assert set(await _ids(client, type="grant,ambassador")) == {"t-grant", "t-amb"}


async def test_facets_match_the_radar(client):
    data = (await client.get("/api/facets")).json()
    assert data["total"] == 4
    assert data["hidden"] == 1 and data["hidden_reasons"] == {"not eligible": 1}
    assert data["type"]["fellowship"] == 1
    assert data["mode"] == {"online": 1, "in-person": 1, "unspecified": 2}
    assert data["source"]["Opportunity Desk"] == 1
    assert "Not eligible" not in data["verdict"]
    everything = (await client.get("/api/facets", params={"show_hidden": "true"})).json()
    assert everything["total"] == 5 and everything["verdict"]["Not eligible"] == 1


async def test_notes_can_be_set_and_cleared(client):
    await client.post("/api/opportunity/t-gsoc/notes", json={"notes": "Ask Dr. K for a reference"})
    assert (await client.get("/api/opportunity/t-gsoc")).json()[
        "notes"
    ] == "Ask Dr. K for a reference"
    await client.post("/api/opportunity/t-gsoc/notes", json={"notes": ""})
    assert (await client.get("/api/opportunity/t-gsoc")).json()["notes"] == ""


async def test_kanban_statuses(client):
    for status in ("saved", "in_progress", "applied", "accepted", "rejected"):
        res = await client.post("/api/opportunity/t-grant/state", json={"status": status})
        assert res.status_code == 200
        assert "t-grant" in await _ids(client, status="pipeline")
    bad = await client.post("/api/opportunity/t-grant/state", json={"status": "hacked"})
    assert bad.status_code == 422


async def test_rescore_endpoint_shares_the_scan_lock(client, monkeypatch):
    from todaytech.core import pipeline

    async def fake_rescore(**kwargs):
        return {"rescored": 4, "total": 5}

    monkeypatch.setattr(pipeline, "rescore_listings", fake_rescore)
    web_app.scan_state["running"] = True
    assert (await client.post("/api/rescore")).status_code == 409
    web_app.scan_state["running"] = False
    assert (await client.post("/api/rescore")).status_code == 200
    status = (await client.get("/api/scan/status")).json()
    assert status["running"] is False and status["result"] == {"rescored": 4}


async def test_stats_ignore_states_of_deleted_listings(client):
    from todaytech.core.database import UserStateRow

    async with get_session() as session:
        session.add(UserStateRow(opportunity_id="deleted-demo-row", status="saved"))
        await session.commit()
    await client.post("/api/opportunity/t-grant/state", json={"status": "saved"})
    assert (await client.get("/api/stats")).json()["saved_count"] == 1


async def test_radar_shows_only_listings_that_fit_the_profile(client, test_profile):
    radar = await _ids(client)
    assert "t-ne" not in radar  # not eligible
    shown = (await client.get("/api/opportunities", params={"show_hidden": "true"})).json()
    hidden = {i["id"]: i["hidden_reason"] for i in shown}
    assert hidden["t-ne"] == "not eligible" and hidden["t-gsoc"] == ""

    # Types you don't follow are hidden too.
    test_profile["profile"] = TEST_PROFILE.model_copy(update={"opportunity_types": ["hackathon"]})
    assert await _ids(client) == ["t-hack"]
    detail = (await client.get("/api/opportunity/t-grant")).json()
    assert detail["hidden_reason"] == "not a type you follow"


async def test_saved_listing_stays_in_pipeline_even_if_hidden(client):
    await client.post("/api/opportunity/t-ne/state", json={"status": "saved"})
    assert "t-ne" in await _ids(client, status="pipeline")
    assert "t-ne" not in await _ids(client)


async def test_digest_leaves_out_listings_that_dont_fit(client, test_profile):
    test_profile["profile"] = TEST_PROFILE.model_copy(update={"opportunity_types": ["hackathon"]})
    data = (await client.get("/api/digest", params={"timeframe": "week"})).json()
    assert [i["id"] for i in data["closing_soon"]] == ["t-hack"]
    assert [i["id"] for i in data["hot_picks"]] == ["t-hack"]
    assert "Test Open Source Grant" not in data["digest_markdown"]
