"""Search collectors must ask every provider for recent results only."""

from types import SimpleNamespace

import httpx
import pytest

from todaytech.collectors.search import (
    BraveSearchCollector,
    GoogleSearchCollector,
    SerpAPICollector,
    SerperCollector,
    TavilyCollector,
    freshness_param,
)


def _settings(window: str = "month") -> SimpleNamespace:
    return SimpleNamespace(
        search_freshness=window,
        tavily_api_key="k",
        brave_search_api_key="k",
        google_search_api_key="k",
        google_search_cx="cx",
        serper_api_key="k",
        serpapi_api_key="k",
    )


class _Recorder:
    """Captures the outgoing request instead of hitting the network."""

    def __init__(self) -> None:
        self.request: httpx.Request | None = None

    def handler(self, request: httpx.Request) -> httpx.Response:
        self.request = request
        return httpx.Response(200, json={})


@pytest.fixture
def recorder(monkeypatch):
    rec = _Recorder()
    real_client = httpx.AsyncClient

    def fake_client(*args, **kwargs):
        kwargs["transport"] = httpx.MockTransport(rec.handler)
        return real_client(*args, **kwargs)

    monkeypatch.setattr("todaytech.collectors.search.httpx.AsyncClient", fake_client)
    return rec


@pytest.mark.parametrize(
    ("cls", "param", "expected"),
    [
        (BraveSearchCollector, "freshness", "pm"),
        (GoogleSearchCollector, "dateRestrict", "m1"),
        (SerpAPICollector, "tbs", "qdr:m"),
    ],
)
async def test_query_string_providers_send_recency(recorder, cls, param, expected):
    collector = cls(cls.__name__, _settings())
    await cls._search.__wrapped__(collector, "q")  # bypass tenacity retries
    assert recorder.request is not None
    assert recorder.request.url.params[param] == expected


@pytest.mark.parametrize(
    ("cls", "field", "expected"),
    [(TavilyCollector, "time_range", "month"), (SerperCollector, "tbs", "qdr:m")],
)
async def test_json_body_providers_send_recency(recorder, cls, field, expected):
    import json

    collector = cls(cls.__name__, _settings())
    await cls._search.__wrapped__(collector, "q")
    assert recorder.request is not None
    assert json.loads(recorder.request.content)[field] == expected


def test_any_disables_the_filter():
    for provider in ("tavily", "brave", "google", "qdr"):
        assert freshness_param(_settings("any"), provider) is None
    assert freshness_param(_settings("week"), "brave") == "pw"
