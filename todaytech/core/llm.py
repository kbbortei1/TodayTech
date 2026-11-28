"""LLM provider abstraction with automatic fallback.

Supports: Gemini (free tier), Groq (free tier), OpenRouter (free models),
and local Ollama.  Providers are tried in order; failures cascade to the next
configured provider.

Two behaviours matter for scan quality:

* **Circuit breaker.** A provider that answers 401/403/404 (bad key, retired
  model) or cannot be reached is switched off for the rest of the client's
  life, so a dead model fails once per scan instead of once per item.
* **Failure accounting.** ``stats`` counts calls that no provider could
  answer, so the pipeline can flag a scan as degraded instead of quietly
  storing unextracted items.

Secrets are never logged; the Gemini key travels in a header, not the URL.
"""

from __future__ import annotations

import asyncio
import json
import time
from dataclasses import dataclass, field
from typing import Any

import httpx
import structlog

log = structlog.get_logger()

DEFAULT_MODELS: dict[str, str] = {
    "gemini": "gemini-3.5-flash",
    # Second Gemini model, tried when the first is overloaded (503) or retired.
    "gemini-lite": "gemini-flash-lite-latest",
    "groq": "openai/gpt-oss-120b",
    "openrouter": "meta-llama/llama-3.3-70b-instruct:free",
    "ollama": "llama3.2",
}

# HTTP statuses that will not fix themselves within one scan.
_FATAL_STATUSES = {401, 403, 404}
# Statuses worth retrying after a pause: rate limits and temporary overload.
_TRANSIENT_STATUSES = {429, 500, 502, 503, 504}
_MAX_RATE_LIMIT_RETRIES = 2
_MAX_RETRY_AFTER_SECONDS = 20.0
# After a provider is still rate-limited once its retries are used up (typically a
# spent free-tier quota), skip it for this long so later items go straight to the fallback.
_QUOTA_COOLDOWN_SECONDS = 60.0


class ProviderDisabledError(RuntimeError):
    """Raised for a provider the circuit breaker has switched off."""


class NotAnObjectError(ValueError):
    """The model answered with valid JSON that isn't an object (e.g. a list)."""


# ---------------------------------------------------------------------------
# Provider implementations
# ---------------------------------------------------------------------------


async def _call_gemini(
    api_key: str, model: str, prompt: str, system: str = "", json_mode: bool = False
) -> str:
    """Call the Google Gemini generateContent API."""
    url = f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"
    headers = {"Content-Type": "application/json", "x-goog-api-key": api_key}

    body: dict[str, Any] = {"contents": [{"role": "user", "parts": [{"text": prompt}]}]}
    if system:
        body["systemInstruction"] = {"parts": [{"text": system}]}
    if json_mode:
        body["generationConfig"] = {"responseMimeType": "application/json"}

    async with httpx.AsyncClient(timeout=60) as client:
        resp = await client.post(url, headers=headers, json=body)
        resp.raise_for_status()
        data = resp.json()

    candidates = data.get("candidates") or []
    if not candidates:
        reason = (data.get("promptFeedback") or {}).get("blockReason", "no candidates")
        raise RuntimeError(f"Gemini returned no answer ({reason})")
    parts = (candidates[0].get("content") or {}).get("parts") or []
    text = "".join(p.get("text", "") for p in parts if not p.get("thought"))
    if not text:
        finish = candidates[0].get("finishReason", "unknown")
        raise RuntimeError(f"Gemini returned an empty answer (finishReason={finish})")
    return text


async def _call_openai_compatible(
    url: str,
    headers: dict[str, str],
    model: str,
    prompt: str,
    system: str,
    json_mode: bool,
) -> str:
    messages = []
    if system:
        messages.append({"role": "system", "content": system})
    messages.append({"role": "user", "content": prompt})

    body: dict[str, Any] = {
        "model": model,
        "messages": messages,
        "temperature": 0.3,
        "max_tokens": 4096,
    }
    if json_mode:
        body["response_format"] = {"type": "json_object"}

    async with httpx.AsyncClient(timeout=60) as client:
        resp = await client.post(url, headers=headers, json=body)
        resp.raise_for_status()
        data = resp.json()
    content = data["choices"][0]["message"]["content"]
    if not content:
        raise RuntimeError("Empty completion")
    return content


async def _call_groq(
    api_key: str, model: str, prompt: str, system: str = "", json_mode: bool = False
) -> str:
    """Call the Groq API (free tier)."""
    return await _call_openai_compatible(
        "https://api.groq.com/openai/v1/chat/completions",
        {"Authorization": f"Bearer {api_key}", "Content-Type": "application/json"},
        model,
        prompt,
        system,
        json_mode,
    )


async def _call_openrouter(
    api_key: str, model: str, prompt: str, system: str = "", json_mode: bool = False
) -> str:
    """Call OpenRouter."""
    return await _call_openai_compatible(
        "https://openrouter.ai/api/v1/chat/completions",
        {
            "Authorization": f"Bearer {api_key}",
            "Content-Type": "application/json",
            "HTTP-Referer": "https://github.com/todaytech",
        },
        model,
        prompt,
        system,
        json_mode,
    )


async def _call_ollama(
    base_url: str, model: str, prompt: str, system: str = "", json_mode: bool = False
) -> str:
    """Call a local Ollama instance."""
    url = f"{base_url.rstrip('/')}/api/chat"

    messages = []
    if system:
        messages.append({"role": "system", "content": system})
    messages.append({"role": "user", "content": prompt})

    body: dict[str, Any] = {"model": model, "messages": messages, "stream": False}
    if json_mode:
        body["format"] = "json"

    # Short connect timeout: if nothing is listening, fail in seconds, not minutes.
    timeout = httpx.Timeout(120, connect=3)
    async with httpx.AsyncClient(timeout=timeout) as client:
        resp = await client.post(url, json=body)
        resp.raise_for_status()
        data = resp.json()
    return data["message"]["content"]


# ---------------------------------------------------------------------------
# Unified LLM client
# ---------------------------------------------------------------------------


@dataclass
class LLMStats:
    """Counters for one client's lifetime (one scan)."""

    calls: int = 0
    failures: int = 0
    by_provider: dict[str, int] = field(default_factory=dict)
    disabled: dict[str, str] = field(default_factory=dict)

    @property
    def failure_rate(self) -> float:
        return self.failures / self.calls if self.calls else 0.0


def _describe_error(exc: Exception) -> str:
    if isinstance(exc, httpx.HTTPStatusError):
        detail = ""
        try:
            payload = exc.response.json()
            err = payload.get("error", payload)
            detail = err.get("message", "") if isinstance(err, dict) else str(err)
        except Exception:
            detail = exc.response.text
        return f"HTTP {exc.response.status_code}: {detail[:200]}".strip()
    return f"{type(exc).__name__}: {str(exc)[:200]}"


def _is_rate_limit(exc: Exception) -> bool:
    return isinstance(exc, httpx.HTTPStatusError) and exc.response.status_code == 429


def _retry_after_seconds(resp: httpx.Response, attempt: int) -> float:
    header = resp.headers.get("retry-after", "")
    try:
        wait = float(header)
    except ValueError:
        wait = 2.0 * (2**attempt)
    return min(max(wait, 0.5), _MAX_RETRY_AFTER_SECONDS)


class LLMClient:
    """Multi-provider LLM client with automatic fallback."""

    def __init__(
        self,
        *,
        gemini_api_key: str = "",
        groq_api_key: str = "",
        openrouter_api_key: str = "",
        ollama_base_url: str = "http://localhost:11434",
        models: dict[str, str] | None = None,
        gemini_fallback_model: str | None = None,
    ) -> None:
        self._models = {**DEFAULT_MODELS, **{k: v for k, v in (models or {}).items() if v}}
        if gemini_fallback_model:
            self._models["gemini-lite"] = gemini_fallback_model
        self._providers: list[tuple[str, str]] = []
        if gemini_api_key:
            self._providers.append(("gemini", gemini_api_key))
            # An explicit "" turns the fallback off; None keeps the default.
            if (
                gemini_fallback_model != ""
                and self._models["gemini-lite"] != self._models["gemini"]
            ):
                self._providers.append(("gemini-lite", gemini_api_key))
        if groq_api_key:
            self._providers.append(("groq", groq_api_key))
        if openrouter_api_key:
            self._providers.append(("openrouter", openrouter_api_key))
        if ollama_base_url:
            self._providers.append(("ollama", ollama_base_url))
        self.stats = LLMStats()
        self._cooldown_until: dict[str, float] = {}

    @property
    def providers(self) -> list[tuple[str, str]]:
        """``(provider, model)`` pairs in fallback order."""
        return [(name, self._models[name]) for name, _ in self._providers]

    def model_for(self, provider: str) -> str:
        return self._models[provider]

    async def generate(
        self,
        prompt: str,
        *,
        system: str = "",
        json_mode: bool = False,
    ) -> str:
        """Generate text, trying providers in order until one succeeds."""
        self.stats.calls += 1
        errors: list[str] = []

        for _round in range(2):
            attempted = False
            for name, key_or_url in self._providers:
                if name in self.stats.disabled or self._cooling(name):
                    continue
                attempted = True
                try:
                    result = await self._call_with_rate_limit(
                        name, key_or_url, prompt, system, json_mode
                    )
                    self.stats.by_provider[name] = self.stats.by_provider.get(name, 0) + 1
                    return result
                except Exception as exc:
                    desc = _describe_error(exc)
                    errors.append(f"{name}: {desc}")
                    if self._is_fatal(exc):
                        self.stats.disabled[name] = desc
                        log.error(
                            "llm.provider_disabled",
                            provider=name,
                            model=self._models[name],
                            reason=desc,
                        )
                    else:
                        if _is_rate_limit(exc):
                            self._cooldown_until[name] = time.monotonic() + _QUOTA_COOLDOWN_SECONDS
                        log.warning("llm.provider_failed", provider=name, error=desc)
            # Everything left is cooling down: wait for the first one rather than failing.
            waits = [
                until - time.monotonic()
                for name, until in self._cooldown_until.items()
                if name not in self.stats.disabled
            ]
            if attempted or not waits:
                break
            await asyncio.sleep(min(max(min(waits), 0.0), _QUOTA_COOLDOWN_SECONDS))

        self.stats.failures += 1
        if not errors:
            raise RuntimeError(
                "No LLM provider available — all were disabled earlier in this run: "
                + "; ".join(f"{k} ({v})" for k, v in self.stats.disabled.items())
            )
        raise RuntimeError("All LLM providers failed. " + " | ".join(errors))

    async def call_provider(
        self, name: str, prompt: str, *, system: str = "", json_mode: bool = False
    ) -> str:
        """Call exactly one provider, with no fallback (used by `todaytech doctor`)."""
        for provider, key_or_url in self._providers:
            if provider == name:
                return await self._dispatch(provider, key_or_url, prompt, system, json_mode)
        raise ValueError(f"Provider not configured: {name}")

    async def generate_json(
        self,
        prompt: str,
        *,
        system: str = "",
    ) -> dict[str, Any]:
        """Generate and parse a JSON object."""
        raw = await self.generate(prompt, system=system, json_mode=True)
        return parse_json_object(raw)

    async def _call_with_rate_limit(
        self, name: str, key_or_url: str, prompt: str, system: str, json_mode: bool
    ) -> str:
        for attempt in range(_MAX_RATE_LIMIT_RETRIES + 1):
            try:
                return await self._dispatch(name, key_or_url, prompt, system, json_mode)
            except httpx.HTTPStatusError as exc:
                status = exc.response.status_code
                if status not in _TRANSIENT_STATUSES or attempt == _MAX_RATE_LIMIT_RETRIES:
                    raise
                wait = _retry_after_seconds(exc.response, attempt)
                log.info("llm.retrying", provider=name, status=status, wait_seconds=wait)
                await asyncio.sleep(wait)
            except httpx.TimeoutException:
                if attempt == _MAX_RATE_LIMIT_RETRIES:
                    raise
                log.info("llm.retrying", provider=name, status="timeout")
        raise AssertionError("unreachable")

    def _cooling(self, name: str) -> bool:
        return time.monotonic() < self._cooldown_until.get(name, 0.0)

    @staticmethod
    def _is_fatal(exc: Exception) -> bool:
        if isinstance(exc, httpx.HTTPStatusError):
            return exc.response.status_code in _FATAL_STATUSES
        # Nothing listening (typically Ollama not running).
        return isinstance(exc, httpx.ConnectError)

    async def _dispatch(
        self, name: str, key_or_url: str, prompt: str, system: str, json_mode: bool
    ) -> str:
        model = self._models[name]
        match name:
            case "gemini" | "gemini-lite":
                return await _call_gemini(key_or_url, model, prompt, system, json_mode)
            case "groq":
                return await _call_groq(key_or_url, model, prompt, system, json_mode)
            case "openrouter":
                return await _call_openrouter(key_or_url, model, prompt, system, json_mode)
            case "ollama":
                return await _call_ollama(key_or_url, model, prompt, system, json_mode)
            case _:
                raise ValueError(f"Unknown LLM provider: {name}")


def parse_json_object(raw: str) -> dict[str, Any]:
    """Parse a JSON object from model output, tolerating code fences and stray prose."""
    cleaned = raw.strip()
    if cleaned.startswith("```"):
        lines = [line for line in cleaned.split("\n") if not line.strip().startswith("```")]
        cleaned = "\n".join(lines).strip()
    try:
        data = json.loads(cleaned)
    except json.JSONDecodeError:
        start, end = cleaned.find("{"), cleaned.rfind("}")
        if start == -1 or end <= start:
            raise
        data = json.loads(cleaned[start : end + 1])
    if not isinstance(data, dict):
        raise NotAnObjectError(f"Expected a JSON object, got {type(data).__name__}")
    return data


def create_llm_client_from_settings(settings: Any) -> LLMClient:
    """Factory that builds an LLMClient from application Settings."""
    return LLMClient(
        gemini_api_key=settings.gemini_api_key,
        groq_api_key=settings.groq_api_key,
        openrouter_api_key=settings.openrouter_api_key,
        ollama_base_url=settings.ollama_base_url,
        gemini_fallback_model=getattr(settings, "gemini_fallback_model", None),
        models={
            "gemini": getattr(settings, "gemini_model", ""),
            "groq": getattr(settings, "groq_model", ""),
            "openrouter": getattr(settings, "openrouter_model", ""),
            "ollama": getattr(settings, "ollama_model", ""),
        },
    )
