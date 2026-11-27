"""Load user-defined sources from ``sources.yaml`` and the profile's source packs.

Both files list entries of the form ``{name, type, value, enabled, tags}``.  Search
queries may use ``{year}`` / ``{next_year}`` placeholders; a hardcoded past year
("scholarship 2025") is rewritten to the current one so old packs keep finding the
current cycle instead of last year's pages.
"""

from __future__ import annotations

import re
from datetime import date
from pathlib import Path
from typing import Any

import structlog
import yaml

from todaytech.core.models import SourceConfig, UserProfile

log = structlog.get_logger()

_YEAR = re.compile(r"\b(20\d{2})\b")


def _read_entries(path: Path) -> list[SourceConfig]:
    if not path.exists():
        return []
    try:
        with open(path, encoding="utf-8") as f:
            data = yaml.safe_load(f) or {}
    except Exception as exc:
        log.warning("sources.load_failed", path=str(path), error=str(exc))
        return []
    entries: list[SourceConfig] = []
    for raw in data.get("sources", []) or []:
        try:
            entries.append(SourceConfig.model_validate(raw))
        except Exception as exc:
            log.warning("sources.bad_entry", path=str(path), entry=raw, error=str(exc))
    return entries


def load_sources(
    settings: Any,
    profile: UserProfile | None = None,
    *,
    source_type: str | None = None,
) -> list[SourceConfig]:
    """Enabled sources from sources.yaml plus each pack named in ``profile.source_packs``."""
    sources_path = Path(getattr(settings, "sources_path", "sources.yaml"))
    packs_dir = Path(getattr(settings, "packs_dir", "sources/packs"))

    entries = _read_entries(sources_path)
    for pack in (profile.source_packs if profile else []) or []:
        pack_path = packs_dir / f"{pack.strip().lower()}.yaml"
        if not pack_path.exists():
            log.warning("sources.pack_missing", pack=pack, path=str(pack_path))
            continue
        entries.extend(_read_entries(pack_path))

    seen: set[tuple[str, str]] = set()
    result: list[SourceConfig] = []
    for entry in entries:
        key = (entry.type, entry.value.strip().lower())
        if not entry.enabled or key in seen:
            continue
        if source_type and entry.type != source_type:
            continue
        seen.add(key)
        result.append(entry)
    return result


def render_query(query: str, today: date | None = None) -> str:
    """Fill ``{year}``/``{next_year}`` and move stale years forward to the current year."""
    year = (today or date.today()).year
    rendered = query.replace("{year}", str(year)).replace("{next_year}", str(year + 1))
    return _YEAR.sub(lambda m: str(year) if int(m[1]) < year else m[1], rendered)


def source_queries(
    settings: Any, profile: UserProfile | None, *, today: date | None = None
) -> list[str]:
    """Search queries contributed by sources.yaml and enabled packs."""
    return [
        render_query(s.value, today)
        for s in load_sources(settings, profile, source_type="search_query")
    ]
