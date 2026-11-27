"""RSS/Atom feed collector using feedparser."""

from __future__ import annotations

import asyncio
from typing import Any

import feedparser
import structlog

from todaytech.collectors import Collector, register_collector
from todaytech.core.config import load_profile
from todaytech.core.sources import load_sources

log = structlog.get_logger()

# Default RSS feeds for opportunity discovery
# scholarshippositions.com was dropped on 2026-11-27: it serves a self-signed TLS certificate.
DEFAULT_FEEDS = [
    "https://www.opportunitydesk.org/feed/",
]


@register_collector("rss")
class RSSCollector(Collector):
    """Collect opportunities from RSS/Atom feeds."""

    @property
    def is_available(self) -> bool:
        return True

    async def collect(self, queries: list[str]) -> list[dict[str, Any]]:
        results: list[dict[str, Any]] = []

        # Defaults + sources.yaml + enabled source packs, each feed fetched once.
        feeds = list(dict.fromkeys(DEFAULT_FEEDS + self._load_user_feeds()))

        for feed_url in feeds:
            try:
                # feedparser is blocking; keep it off the event loop.
                feed = await asyncio.to_thread(feedparser.parse, feed_url)
                if not feed.entries and getattr(feed, "bozo", False):
                    log.warning(
                        "rss.feed_unreadable",
                        url=feed_url,
                        error=str(getattr(feed, "bozo_exception", "unknown error"))[:200],
                    )
                    continue
                for entry in feed.entries[:15]:
                    results.append(
                        {
                            "title": entry.get("title", ""),
                            "source_url": entry.get("link", ""),
                            "raw_text": (entry.get("summary") or "")[:1500],
                            "published_at": entry.get("published") or entry.get("updated"),
                            "source_name": f"rss:{feed.feed.get('title', feed_url)[:30]}",
                        }
                    )
                log.debug("rss.parsed", url=feed_url, entries=len(feed.entries))
            except Exception as exc:
                log.warning("rss.feed_failed", url=feed_url, error=str(exc))

        return results

    def _load_user_feeds(self) -> list[str]:
        """Feed URLs from sources.yaml and the profile's enabled source packs."""
        try:
            profile_path = getattr(self.settings, "profile_path", None)
            profile = load_profile(profile_path) if self.settings is not None else None
            return [s.value for s in load_sources(self.settings, profile, source_type="rss")]
        except Exception as exc:
            log.warning("rss.sources_load_failed", error=str(exc))
            return []
