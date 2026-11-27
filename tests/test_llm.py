"""Tests for the multi-provider LLM client: fallback, circuit breaker, retries, parsing."""

import httpx
import pytest

from todaytech.core.llm import LLMClient, parse_json_object


def _status_error(status: int) -> httpx.HTTPStatusError:
    request = httpx.Request("POST", "https://example.invalid")
    response = httpx.Response(status, request=request, json={"error": {"message": "gone"}})
    return httpx.HTTPStatusError("err", request=request, response=response)


async def _no_sleep(_seconds):
    return None


async def test_retired_model_is_disabled_after_one_failure(monkeypatch):
    client = LLMClient(
        gemini_api_key="k", groq_api_key="k", ollama_base_url="", gemini_fallback_model=""
    )
    calls: list[str] = []

    async def fake_dispatch(self, name, key, prompt, system, json_mode):
        calls.append(name)
        if name == "gemini":
            raise _status_error(404)
        return '{"ok": true}'

    monkeypatch.setattr(LLMClient, "_dispatch", fake_dispatch)
    for _ in range(3):
        assert await client.generate_json("p") == {"ok": True}

    assert calls.count("gemini") == 1  # circuit breaker: never retried after the 404
    assert calls.count("groq") == 3
    assert "gemini" in client.stats.disabled
    assert client.stats.failures == 0


async def test_overloaded_model_is_retried_then_falls_back(monkeypatch):
    client = LLMClient(gemini_api_key="k", ollama_base_url="")
    calls: list[tuple[str, str]] = []

    async def fake_dispatch(self, name, key, prompt, system, json_mode):
        calls.append((name, self.model_for(name)))
        if name == "gemini":
            raise _status_error(503)
        return "fine"

    monkeypatch.setattr(LLMClient, "_dispatch", fake_dispatch)
    monkeypatch.setattr("todaytech.core.llm.asyncio.sleep", _no_sleep)

    assert await client.generate("p") == "fine"
    assert [n for n, _ in calls].count("gemini") == 3  # first try + 2 retries
    assert calls[-1] == ("gemini-lite", "gemini-flash-lite-latest")
    assert "gemini" not in client.stats.disabled  # overload is temporary, not fatal


async def test_quota_exhausted_provider_is_skipped_for_later_calls(monkeypatch):
    client = LLMClient(gemini_api_key="k", ollama_base_url="")
    calls: list[str] = []

    async def fake_dispatch(self, name, key, prompt, system, json_mode):
        calls.append(name)
        if name == "gemini":
            raise _status_error(429)
        return "fine"

    monkeypatch.setattr(LLMClient, "_dispatch", fake_dispatch)
    monkeypatch.setattr("todaytech.core.llm.asyncio.sleep", _no_sleep)

    for _ in range(4):
        assert await client.generate("p") == "fine"
    assert calls.count("gemini") == 3  # retried on the first call only, then cooled down
    assert calls.count("gemini-lite") == 4


async def test_all_providers_dead_counts_failures(monkeypatch):
    client = LLMClient(gemini_api_key="k", ollama_base_url="")

    async def fake_dispatch(self, name, key, prompt, system, json_mode):
        raise _status_error(404)

    monkeypatch.setattr(LLMClient, "_dispatch", fake_dispatch)
    for _ in range(2):
        with pytest.raises(RuntimeError):
            await client.generate("p")
    assert client.stats.failures == 2
    assert set(client.stats.disabled) == {"gemini", "gemini-lite"}


def test_models_are_configurable():
    client = LLMClient(gemini_api_key="k", models={"gemini": "gemini-x", "groq": ""})
    assert client.model_for("gemini") == "gemini-x"
    assert client.model_for("groq") == "openai/gpt-oss-120b"  # empty override keeps default


@pytest.mark.parametrize(
    "raw",
    ['{"a": 1}', '```json\n{"a": 1}\n```', 'Sure! Here it is: {"a": 1} Hope that helps.'],
)
def test_parse_json_object_tolerates_wrapping(raw):
    assert parse_json_object(raw) == {"a": 1}
