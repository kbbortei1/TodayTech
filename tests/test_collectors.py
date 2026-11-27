"""Collector tests against saved real responses (captured from the live sites 2026-11-27).

If a site changes its format, re-capture the fixture and these tests show exactly
which fields broke.
"""

import json
from datetime import date
from pathlib import Path
from types import SimpleNamespace

import httpx
import pytest

from todaytech.collectors import platforms
from todaytech.collectors.platforms import (
    DevfolioCollector,
    DevpostCollector,
    HackerEarthCollector,
    KaggleCollector,
    MLHCollector,
    mlh_season,
)
from todaytech.core.dates import parse_date
from todaytech.core.pipeline import _dict_to_opportunity

FIXTURES = Path(__file__).parent / "fixtures"


def _fixture(name: str) -> str:
    return (FIXTURES / name).read_text(encoding="utf-8")


@pytest.fixture
def serve(monkeypatch):
    """Route collector HTTP calls to fixtures; robots.txt is absent (= allowed)."""
    routes: dict[str, httpx.Response] = {}
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        if request.url.path == "/robots.txt":
            return httpx.Response(404)
        for prefix, response in routes.items():
            if str(request.url).startswith(prefix):
                return response
        return httpx.Response(500, text=f"unrouted {request.url}")

    def fake_client() -> httpx.AsyncClient:
        return httpx.AsyncClient(transport=httpx.MockTransport(handler), follow_redirects=True)

    monkeypatch.setattr(platforms, "_client", fake_client)
    monkeypatch.setattr(platforms, "_robots_cache", {})
    return SimpleNamespace(routes=routes, seen=seen)


async def _collect(cls):
    collector = cls(cls.__name__, SimpleNamespace())
    return await cls.collect.__wrapped__(collector, [])  # skip tenacity retries


async def test_devpost(serve):
    serve.routes["https://devpost.com/api/hackathons"] = httpx.Response(
        200, text=_fixture("devpost_hackathons.json")
    )
    items = await _collect(DevpostCollector)
    assert len(items) == 3
    first = items[0]
    assert first["type"] == "hackathon"
    assert parse_date(first["deadline"]) is not None  # "Nov 18 - 27, 2026" style range
    assert first["raw_text"]  # built from themes/prizes now that "tagline" is gone
    assert "<span" not in first["reward"]
    # Must convert without the old raw_text=None validation crash.
    assert _dict_to_opportunity(first).title == first["title"]


async def test_devpost_paginates_until_total(serve):
    page = json.loads(_fixture("devpost_hackathons.json"))
    page["meta"]["total_count"] = 30
    page["hackathons"] = page["hackathons"] * 9  # 27 per page > per_page
    serve.routes["https://devpost.com/api/hackathons"] = httpx.Response(200, json=page)
    collector = DevpostCollector("devpost", SimpleNamespace())
    collector.per_page = 27
    items = await DevpostCollector.collect.__wrapped__(collector, [])
    api_calls = [r for r in serve.seen if r.url.path == "/api/hackathons"]
    assert len(api_calls) == 2 and len(items) == 54


async def test_mlh_reads_embedded_page_data(serve):
    serve.routes["https://www.mlh.com/seasons/"] = httpx.Response(
        200, text=_fixture("mlh_season.html")
    )
    items = await _collect(MLHCollector)
    assert len(items) == 2
    assert all(parse_date(i["deadline"]) for i in items)
    assert all(i["application_url"].startswith("http") for i in items)
    assert items[0]["mode"] in ("in-person", "online", "hybrid")


def test_mlh_season_rolls_over_in_july():
    assert mlh_season(date(2026, 6, 30)) == 2026
    assert mlh_season(date(2026, 7, 1)) == 2027
    assert mlh_season(date(2026, 11, 27)) == 2027


async def test_devfolio_uses_registration_deadline(serve):
    raw = json.loads(_fixture("devfolio_search.json"))
    serve.routes["https://api.devfolio.co/"] = httpx.Response(200, json=raw)
    items = await _collect(DevfolioCollector)
    assert len(items) == 2
    setting = raw["hits"]["hits"][0]["_source"]["hackathon_setting"]
    assert items[0]["deadline"] == setting["reg_ends_at"]
    assert items[0]["source_url"].endswith(".devfolio.co/")


async def test_hackerearth_skips_finished_events(serve):
    serve.routes["https://www.hackerearth.com/"] = httpx.Response(
        200, text=_fixture("hackerearth_events.json")
    )
    items = await _collect(HackerEarthCollector)
    titles = [i["title"] for i in items]
    assert "Old Finished Challenge" not in titles
    assert len(items) == 1 and parse_date(items[0]["deadline"]) is not None


async def test_robots_disallow_is_respected(serve, monkeypatch):
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/robots.txt":
            return httpx.Response(200, text="User-agent: *\nDisallow: /api/")
        raise AssertionError("fetched a disallowed URL")

    monkeypatch.setattr(
        platforms,
        "_client",
        lambda: httpx.AsyncClient(transport=httpx.MockTransport(handler)),
    )
    assert await _collect(DevpostCollector) == []


def test_kaggle_is_opt_in():
    assert not KaggleCollector("kaggle", SimpleNamespace()).is_available
    configured = SimpleNamespace(kaggle_username="me", kaggle_key="k")
    assert KaggleCollector("kaggle", configured).is_available


def test_removed_collectors_are_not_registered():
    from todaytech.collectors import _load_all_collector_modules, _registry

    _load_all_collector_modules()
    assert "unstop" not in _registry and "lablab" not in _registry
