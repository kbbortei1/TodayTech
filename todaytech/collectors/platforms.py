"""Platform collectors — Devpost, MLH, Devfolio, HackerEarth, Kaggle.

Each collector reads the structured data a platform publishes (a public JSON
API, or the JSON a page embeds for its own front end) rather than scraping CSS
classes, which change with every redesign.  robots.txt is checked before each
fetch via :func:`robots_allows`.

Verified against the live sites on 2026-11-27.  Removed then:

* **Unstop** answers this client with HTTP 403; we respect the block.
* **Lablab.ai** now redirects to starfieldlabs.ai, and its listing has no dates
  (mostly past events), which would bring stale items back into the radar.
"""

from __future__ import annotations

import json
import re
import urllib.robotparser
from datetime import date
from typing import Any
from urllib.parse import urljoin, urlparse

import httpx
import structlog
from bs4 import BeautifulSoup, Tag
from tenacity import retry, stop_after_attempt, wait_exponential

from todaytech.collectors import Collector, register_collector

log = structlog.get_logger()

USER_AGENT = "TodayTech/1.0 (https://github.com/todaytech; opportunity-radar)"
_HEADERS = {"User-Agent": USER_AGENT, "Accept": "text/html,application/json"}
_TIMEOUT = httpx.Timeout(30, connect=10)

_robots_cache: dict[str, urllib.robotparser.RobotFileParser | None] = {}


async def robots_allows(client: httpx.AsyncClient, url: str) -> bool:
    """True unless the site's robots.txt disallows ``url`` for TodayTech."""
    parsed = urlparse(url)
    origin = f"{parsed.scheme}://{parsed.netloc}"
    if origin not in _robots_cache:
        parser: urllib.robotparser.RobotFileParser | None = None
        try:
            resp = await client.get(f"{origin}/robots.txt")
            if resp.status_code == 200:
                parser = urllib.robotparser.RobotFileParser()
                parser.parse(resp.text.splitlines())
        except httpx.HTTPError as exc:
            log.debug("robots.fetch_failed", origin=origin, error=str(exc))
        _robots_cache[origin] = parser  # None = no robots.txt = allowed
    parser = _robots_cache[origin]
    allowed = parser is None or parser.can_fetch("TodayTech", url)
    if not allowed:
        log.warning("robots.disallowed", url=url)
    return allowed


def _client() -> httpx.AsyncClient:
    return httpx.AsyncClient(timeout=_TIMEOUT, headers=_HEADERS, follow_redirects=True)


def _strip_html(text: Any, sep: str = " ") -> str:
    if not text:
        return ""
    return " ".join(BeautifulSoup(str(text), "html.parser").get_text(sep).split())


def _is_zero_amount(text: str) -> bool:
    return bool(re.fullmatch(r"\D*0+(?:\.0+)?\D*", text))


def _names(items: Any) -> list[str]:
    return [str(i.get("name")) for i in items or [] if isinstance(i, dict) and i.get("name")]


# ---------------------------------------------------------------------------
# Devpost
# ---------------------------------------------------------------------------


@register_collector("devpost")
class DevpostCollector(Collector):
    """Open hackathons from Devpost's public listing API."""

    url = "https://devpost.com/api/hackathons"
    per_page = 25
    max_pages = 4

    @retry(stop=stop_after_attempt(3), wait=wait_exponential(min=2, max=15))
    async def collect(self, queries: list[str]) -> list[dict[str, Any]]:
        results: list[dict[str, Any]] = []
        async with _client() as client:
            if not await robots_allows(client, self.url):
                return []
            for page in range(1, self.max_pages + 1):
                resp = await client.get(
                    self.url,
                    params={
                        "status[]": "open",
                        "order_by": "deadline",
                        "page": page,
                        "per_page": self.per_page,
                    },
                )
                resp.raise_for_status()
                data = resp.json()
                hackathons = data.get("hackathons", [])
                results.extend(self._to_item(h) for h in hackathons)
                total = (data.get("meta") or {}).get("total_count", 0)
                if len(hackathons) < self.per_page or len(results) >= total:
                    break
        return results

    @staticmethod
    def _to_item(h: dict[str, Any]) -> dict[str, Any]:
        location = (h.get("displayed_location") or {}).get("location") or "Online"
        # "$<span data-currency-value>0</span>" → "$0"
        prize = _strip_html(h.get("prize_amount"), sep="")
        if _is_zero_amount(prize):
            prize = ""
        themes = _names(h.get("themes"))
        invite_only = bool(h.get("invite_only"))
        # Devpost dropped its "tagline" field; build the text the LLM reads from what remains.
        raw_parts = [
            f"Hackathon: {h.get('title', '')}",
            f"Themes: {', '.join(themes)}" if themes else "",
            f"Prizes: {prize}" if prize else "",
            f"Submission period: {h.get('submission_period_dates', '')}",
            f"Time left: {h.get('time_left_to_submission', '')}",
            f"Location: {location}",
            "Invite only." if invite_only else "",
        ]
        return {
            "title": h.get("title", ""),
            "type": "hackathon",
            "organizer": h.get("organization_name") or "",
            "deadline": h.get("submission_period_dates", ""),
            "location": location,
            "mode": "online" if location.lower() == "online" else "in-person",
            "reward": prize,
            "eligibility_text": (
                _strip_html(h.get("eligibility_requirement_invite_only_description"))
                or ("Invite only" if invite_only else "")
            ),
            "application_url": h.get("url", ""),
            "source_url": h.get("url", ""),
            "source_name": "devpost",
            "raw_text": "\n".join(p for p in raw_parts if p),
        }


# ---------------------------------------------------------------------------
# MLH
# ---------------------------------------------------------------------------


def mlh_season(today: date | None = None) -> int:
    """MLH seasons are named for the year they end: the 2027 season launched July 2026."""
    today = today or date.today()
    return today.year + 1 if today.month >= 7 else today.year


@register_collector("mlh")
class MLHCollector(Collector):
    """Upcoming MLH member events, from the JSON the season page embeds (Inertia props)."""

    @retry(stop=stop_after_attempt(3), wait=wait_exponential(min=2, max=15))
    async def collect(self, queries: list[str]) -> list[dict[str, Any]]:
        url = f"https://www.mlh.com/seasons/{mlh_season()}/events"
        async with _client() as client:
            if not await robots_allows(client, url):
                return []
            resp = await client.get(url)
            resp.raise_for_status()
        return self.parse(resp.text, base_url=url)

    @staticmethod
    def parse(html: str, *, base_url: str) -> list[dict[str, Any]]:
        script = BeautifulSoup(html, "html.parser").find("script", attrs={"data-page": True})
        payload = script.string if isinstance(script, Tag) else None
        if not payload:
            log.warning("mlh.no_page_data", url=base_url)
            return []
        props = json.loads(payload).get("props", {})

        results = []
        for ev in props.get("upcomingEvents", []) or []:
            website = ev.get("websiteUrl") or urljoin(base_url, ev.get("url") or "")
            fmt = (ev.get("formatType") or "").lower()
            mode = {"physical": "in-person", "digital": "online", "hybrid": "hybrid"}.get(
                fmt, ev.get("formatLabel") or ""
            )
            starts = ev.get("startsAt") or ""
            results.append(
                {
                    "title": ev.get("name", ""),
                    "type": "hackathon",
                    "organizer": ev.get("organizationName") or "MLH",
                    # Registration for MLH events closes when the event starts.
                    "deadline": starts,
                    "start_date": starts,
                    "location": ev.get("location") or "",
                    "mode": mode,
                    "application_url": website,
                    "source_url": website,
                    "source_name": "mlh",
                    "raw_text": (
                        f"MLH member hackathon {ev.get('name', '')}, {ev.get('dateRange', '')}, "
                        f"{ev.get('location') or 'location TBA'} ({ev.get('formatLabel', '')}). "
                        "Registration closes when the event starts."
                    ),
                }
            )
        return results


# ---------------------------------------------------------------------------
# Devfolio
# ---------------------------------------------------------------------------


@register_collector("devfolio")
class DevfolioCollector(Collector):
    """Hackathons with open applications, from Devfolio's public search API."""

    url = "https://api.devfolio.co/api/search/hackathons"

    @retry(stop=stop_after_attempt(3), wait=wait_exponential(min=2, max=15))
    async def collect(self, queries: list[str]) -> list[dict[str, Any]]:
        async with _client() as client:
            if not await robots_allows(client, self.url):
                return []
            resp = await client.post(
                self.url, json={"type": "application_open", "from": 0, "size": 30}
            )
            resp.raise_for_status()
            data = resp.json()
        return [
            self._to_item(hit.get("_source", {})) for hit in data.get("hits", {}).get("hits", [])
        ]

    @staticmethod
    def _to_item(src: dict[str, Any]) -> dict[str, Any]:
        setting = src.get("hackathon_setting") or {}
        sub = setting.get("subdomain") or src.get("slug", "")
        url = f"https://{sub}.devfolio.co/" if sub else "https://devfolio.co/hackathons"
        place = ", ".join(p for p in (src.get("city"), src.get("country")) if p)
        themes = _names(src.get("themes"))
        raw_parts = [
            src.get("tagline") or "",
            f"Themes: {', '.join(themes)}" if themes else "",
            _strip_html(src.get("desc"))[:1500],
        ]
        return {
            "title": src.get("name", ""),
            "type": "hackathon",
            "organizer": src.get("hosted_by") if isinstance(src.get("hosted_by"), str) else "",
            # The application deadline, not the end of the event.
            "deadline": setting.get("reg_ends_at") or src.get("ends_at") or "",
            "start_date": src.get("starts_at") or "",
            "location": "Online" if src.get("is_online") else (place or src.get("location") or ""),
            "mode": "online" if src.get("is_online") else "in-person",
            "eligibility_text": "Women only" if setting.get("women_only") else "",
            "application_url": setting.get("external_apply_url") or url,
            "source_url": url,
            "source_name": "devfolio",
            "raw_text": "\n".join(p for p in raw_parts if p),
        }


# ---------------------------------------------------------------------------
# HackerEarth
# ---------------------------------------------------------------------------


@register_collector("hackerearth")
class HackerEarthCollector(Collector):
    """Ongoing and upcoming challenges from HackerEarth's public events feed."""

    url = "https://www.hackerearth.com/chrome-extension/events/"

    @retry(stop=stop_after_attempt(3), wait=wait_exponential(min=2, max=15))
    async def collect(self, queries: list[str]) -> list[dict[str, Any]]:
        async with _client() as client:
            if not await robots_allows(client, self.url):
                return []
            resp = await client.get(self.url)
            resp.raise_for_status()
            data = resp.json()
        return [
            self._to_item(ev)
            for ev in data.get("response", [])
            if str(ev.get("status", "")).upper() in ("ONGOING", "UPCOMING")
        ]

    @staticmethod
    def _to_item(ev: dict[str, Any]) -> dict[str, Any]:
        url = ev.get("url", "")
        is_hackathon = "/hackathon/" in url
        description = " ".join(str(ev.get("description") or "").split())
        return {
            "title": ev.get("title", ""),
            "type": "hackathon" if is_hackathon else "competition",
            "organizer": "HackerEarth" if ev.get("is_hackerearth") else "",
            "deadline": ev.get("end_utc_tz") or ev.get("end_date") or "",
            "start_date": ev.get("start_utc_tz") or ev.get("date") or "",
            "mode": "online",
            "location": "Online",
            "eligibility_text": "College students" if ev.get("college") else "",
            "application_url": url,
            "source_url": url,
            "source_name": "hackerearth",
            "raw_text": (
                f"{ev.get('challenge_type', '')}: {description}\n"
                f"Runs {ev.get('start_timestamp', '')} to {ev.get('end_timestamp', '')}."
            ),
        }


# ---------------------------------------------------------------------------
# Kaggle (opt-in: needs an API token)
# ---------------------------------------------------------------------------


@register_collector("kaggle")
class KaggleCollector(Collector):
    """Active Kaggle competitions via the official API.

    The public competitions page is rendered by JavaScript, so it can't be read
    without a browser.  Set KAGGLE_USERNAME and KAGGLE_KEY (from kaggle.com →
    Settings → API) to enable this collector.
    """

    url = "https://www.kaggle.com/api/v1/competitions/list"

    @property
    def is_available(self) -> bool:
        return bool(
            getattr(self.settings, "kaggle_username", "")
            and getattr(self.settings, "kaggle_key", "")
        )

    @retry(stop=stop_after_attempt(3), wait=wait_exponential(min=2, max=15))
    async def collect(self, queries: list[str]) -> list[dict[str, Any]]:
        auth = (self.settings.kaggle_username, self.settings.kaggle_key)
        async with _client() as client:
            resp = await client.get(
                self.url, params={"sortBy": "latestDeadline", "page": 1}, auth=auth
            )
            resp.raise_for_status()
            data = resp.json()
        competitions = data if isinstance(data, list) else data.get("competitions", [])
        return [self._to_item(c) for c in competitions]

    @staticmethod
    def _to_item(c: dict[str, Any]) -> dict[str, Any]:
        ref = str(c.get("ref") or "")
        url = ref if ref.startswith("http") else f"https://www.kaggle.com/competitions/{ref}"
        reward = str(c.get("reward") or "")
        return {
            "title": c.get("title", ""),
            "type": "competition",
            "organizer": c.get("organizationName") or "Kaggle",
            "deadline": c.get("deadline") or "",
            "mode": "online",
            "location": "Online",
            "reward": "" if reward.lower() in ("", "knowledge", "kudos") else reward,
            "application_url": url,
            "source_url": url,
            "source_name": "kaggle",
            "raw_text": re.sub(r"\s+", " ", str(c.get("description") or "")),
        }
