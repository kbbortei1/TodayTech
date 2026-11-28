"""Fetch a listing's own page and reduce it to readable text for the LLM.

Search APIs and RSS feeds return a sentence or two; the deadline and the
eligibility rules are almost always on the page itself.  This is used for
unstructured items that still have no deadline after collection.

Social networks are skipped: they serve login walls to anonymous clients.
robots.txt is respected, and only HTML responses are read (capped in size).
"""

from __future__ import annotations

import re
from urllib.parse import urlparse

import httpx
import structlog
from bs4 import BeautifulSoup

from todaytech.collectors.platforms import USER_AGENT, robots_allows

log = structlog.get_logger()

PAGE_TEXT_LIMIT = 6000
_MAX_BYTES = 2_000_000
_SKIP_HOSTS = (
    "instagram.com",
    "facebook.com",
    "fb.com",
    "linkedin.com",
    "x.com",
    "twitter.com",
    "tiktok.com",
    "youtube.com",
    "youtu.be",
    "threads.net",
)
_NOISE_TAGS = ("script", "style", "noscript", "svg", "nav", "header", "footer", "form", "aside")


def should_fetch(url: str) -> bool:
    """Whether ``url`` is worth fetching (http(s), and not a login-walled social site)."""
    parsed = urlparse(url or "")
    if parsed.scheme not in ("http", "https") or not parsed.netloc:
        return False
    host = parsed.netloc.lower().split(":")[0]
    return not any(host == h or host.endswith("." + h) for h in _SKIP_HOSTS)


def page_client() -> httpx.AsyncClient:
    return httpx.AsyncClient(
        timeout=httpx.Timeout(15, connect=8),
        headers={"User-Agent": USER_AGENT, "Accept": "text/html,application/xhtml+xml"},
        follow_redirects=True,
    )


def html_to_text(html: str, limit: int = PAGE_TEXT_LIMIT) -> str:
    """Title, meta description and the main readable text of an HTML page."""
    soup = BeautifulSoup(html, "html.parser")
    title = soup.title.get_text(" ", strip=True) if soup.title else ""
    meta = soup.find("meta", attrs={"name": "description"})
    description = str(meta.get("content", "")) if meta is not None and hasattr(meta, "get") else ""

    for tag in soup(_NOISE_TAGS):
        tag.decompose()
    body = soup.find("main") or soup.find("article") or soup.body or soup
    lines = [re.sub(r"\s+", " ", ln).strip() for ln in body.get_text("\n").splitlines()]
    text = "\n".join(ln for ln in lines if len(ln) > 1)

    parts = [p for p in (title, description, text) if p]
    return "\n".join(parts)[:limit]


async def fetch_page_text(client: httpx.AsyncClient, url: str) -> str:
    """Readable text of ``url``, or "" if it can't or shouldn't be fetched."""
    if not should_fetch(url):
        return ""
    try:
        if not await robots_allows(client, url):
            return ""
        async with client.stream("GET", url) as resp:
            if resp.status_code != 200:
                return ""
            content_type = resp.headers.get("content-type", "")
            if "html" not in content_type:
                return ""
            body = b""
            async for chunk in resp.aiter_bytes():
                body += chunk
                if len(body) > _MAX_BYTES:
                    break
        return html_to_text(body.decode(resp.encoding or "utf-8", errors="replace"))
    except (httpx.HTTPError, UnicodeError, ValueError) as exc:
        log.debug("page.fetch_failed", url=url, error=str(exc)[:200])
        return ""
