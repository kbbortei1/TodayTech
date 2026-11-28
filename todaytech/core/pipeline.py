"""Intelligence pipeline — collect → normalize → dedupe → extract → score → store.

This is the central orchestrator that runs a full scan cycle.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from typing import Any
from urllib.parse import urlparse, urlunparse

import structlog
from sqlalchemy import select
from thefuzz import fuzz

from todaytech.apply.cv import load_cv_profile, with_cv_skills
from todaytech.collectors import get_all_collectors
from todaytech.collectors.pages import fetch_page_text, page_client, should_fetch
from todaytech.core.config import get_settings, load_profile
from todaytech.core.database import (
    OpportunityRow,
    ScanRow,
    get_last_scan,
    get_session,
    refresh_lifecycle,
    upsert_opportunity,
)
from todaytech.core.dates import parse_date
from todaytech.core.eligibility import (
    LLM_UNAVAILABLE_REASON,
    check_eligibility,
    rule_check,
)
from todaytech.core.llm import LLMClient, NotAnObjectError, create_llm_client_from_settings
from todaytech.core.models import EligibilityVerdict, Opportunity, OpportunityType, UserProfile
from todaytech.core.scam_filter import check_scam
from todaytech.core.scoring import compute_fit_score
from todaytech.core.sources import source_queries

log = structlog.get_logger()


# ---------------------------------------------------------------------------
# Query generation
# ---------------------------------------------------------------------------


def _cycle_years(today: date | None = None) -> str:
    """Years worth searching for: this year and the next application cycle."""
    year = (today or date.today()).year
    return f"{year} {year + 1}"


def generate_queries(profile: UserProfile, *, today: date | None = None) -> list[str]:
    """Generate search queries from the user's profile."""
    queries: list[str] = []
    types = profile.opportunity_types
    years = _cycle_years(today)
    this_year = (today or date.today()).year

    for opp_type in types:
        if opp_type == "ambassador":
            queries.extend(_ambassador_queries(profile, years))
            continue

        # Base query
        queries.append(f"{opp_type} {profile.field_of_study} {years}")

        # Country-specific
        if profile.country:
            queries.append(f"{opp_type} for {profile.country} students {profile.field_of_study}")

        # Level-specific
        queries.append(f"{opp_type} {profile.level} {profile.field_of_study}")

    # Skill-based queries
    for skill in profile.skills[:5]:
        queries.append(f"hackathon {skill} {this_year} open")
        queries.append(f"scholarship {skill} students")

    # Interest-based queries
    for interest in profile.interests[:3]:
        queries.append(f"opportunities {interest} students {profile.country}")

    # Site-specific queries for LinkedIn/Facebook
    if profile.country:
        queries.append(
            f"site:linkedin.com scholarship {profile.country} students {profile.field_of_study}"
        )
        queries.append(f"site:linkedin.com internship {profile.field_of_study} {profile.country}")

    return queries


def _ambassador_queries(profile: UserProfile, years: str) -> list[str]:
    """Queries for campus/student ambassador programs run by tech companies and communities."""
    queries = [
        f"tech campus ambassador program {years} apply students",
        f"student ambassador program tech company university {years}",
        f"developer student community lead application {years}",
        f"campus ambassador {profile.field_of_study} students apply",
    ]
    if profile.country:
        queries.append(f"campus ambassador program {profile.country} university tech")
        queries.append(f"site:linkedin.com campus ambassador tech {profile.country}")
    return queries


# ---------------------------------------------------------------------------
# URL canonicalization
# ---------------------------------------------------------------------------


def canonicalize_url(url: str) -> str:
    """Normalize a URL for deduplication."""
    if not url:
        return ""
    parsed = urlparse(url.strip().lower())
    # Remove tracking params, fragments
    clean_path = parsed.path.rstrip("/")
    return urlunparse((parsed.scheme, parsed.netloc, clean_path, "", "", ""))


# ---------------------------------------------------------------------------
# Deduplication
# ---------------------------------------------------------------------------


def generate_external_id(item: dict[str, Any]) -> str:
    """Generate a stable external ID for deduplication."""
    url = canonicalize_url(item.get("source_url", "") or item.get("application_url", ""))
    if url:
        return hashlib.sha256(url.encode()).hexdigest()[:16]
    # Fall back to title hash
    title = item.get("title", "").strip().lower()
    return hashlib.sha256(title.encode()).hexdigest()[:16]


def is_duplicate(
    item: dict[str, Any], seen: dict[str, dict[str, Any]], threshold: int = 85
) -> bool:
    """Check if an item is a duplicate via URL match or fuzzy title match."""
    ext_id = generate_external_id(item)
    if ext_id in seen:
        return True

    title = item.get("title", "").strip()
    for existing in seen.values():
        existing_title = existing.get("title", "").strip()
        if fuzz.ratio(title.lower(), existing_title.lower()) >= threshold:
            return True

    return False


# ---------------------------------------------------------------------------
# LLM extraction
# ---------------------------------------------------------------------------

_EXTRACT_PROMPT = """Extract structured opportunity data from this raw text.

TODAY'S DATE: {today}

RAW TEXT:
{raw_text}

TITLE: {title}
SOURCE URL: {source_url}

Return JSON with these fields (use null for unknown):
{{
  "title": "string",
  "type": "hackathon|internship|scholarship|fellowship|grant|program|competition|ambassador|other",
  "organizer": "string",
  "deadline": "YYYY-MM-DD or null",
  "start_date": "YYYY-MM-DD or null",
  "location": "string",
  "mode": "online|in-person|hybrid",
  "cost": 0,
  "eligibility_text": "string",
  "countries_allowed": ["list", "of", "countries"] or [],
  "level_required": "string or empty",
  "field_required": "string or empty",
  "reward": "string describing prizes/benefits",
  "application_url": "string",
  "expired": true or false,
  "confidence": 0.0 to 1.0
}}

RULES:
- Use type "ambassador" for campus/student ambassador, student champion, community lead, or
  student developer advocate programs where students represent an organization on campus.
- Never invent deadlines. If unsure, use null. Resolve relative dates ("closes this Friday")
  against TODAY'S DATE only when the text makes the reference date clear.
- expired: true if the deadline is before TODAY'S DATE, or the text is clearly about a past
  edition/cycle (e.g. a 2024 cohort with no newer dates). Otherwise false.
- Extract actual data from the text; do not hallucinate.
- confidence: 0.9+ if clearly an opportunity, 0.5-0.9 if uncertain, <0.5 if probably not an opportunity.
- A page that lists many different opportunities (a roundup, "74 upcoming hackathons", a job
  board search page), a news article, or a social media post with no application details is
  not a single opportunity: set confidence below 0.3.
"""

_RAW_TEXT_LIMIT = 3000

# Fields the LLM may fill. Values a collector already supplied are kept: a platform API's
# organizer or deadline is more trustworthy than a model's reading of a snippet.
_EXTRACTABLE_FIELDS = (
    "type",
    "organizer",
    "deadline",
    "start_date",
    "location",
    "mode",
    "cost",
    "eligibility_text",
    "countries_allowed",
    "level_required",
    "field_required",
    "reward",
    "application_url",
    "confidence",
)


def _is_empty(value: Any) -> bool:
    return value is None or value == "" or value == [] or value == "other"


async def extract_opportunity(
    item: dict[str, Any],
    llm: LLMClient,
    *,
    today: date | None = None,
) -> tuple[dict[str, Any], bool]:
    """Use the LLM to fill in fields the collector couldn't supply.

    Returns ``(merged_item, extraction_succeeded)``.  On failure the item comes back
    unchanged and the caller must not treat its empty fields as "no restrictions".
    """
    today = today or date.today()
    item = dict(item)
    # Normalise a platform-supplied deadline first; if it can't be parsed, let the LLM try.
    for key in ("deadline", "start_date"):
        parsed = parse_date(item.get(key))
        item[key] = parsed.isoformat() if parsed else None

    try:
        data = await llm.generate_json(
            _EXTRACT_PROMPT.format(
                today=today.isoformat(),
                raw_text=(item.get("raw_text") or "")[:_RAW_TEXT_LIMIT],
                title=item.get("title") or "",
                source_url=item.get("source_url") or "",
            ),
            system="You are a data extraction engine for student opportunities.",
        )
    except NotAnObjectError:
        # The model answered with a list: the page describes many things, not one listing.
        return {**item, "confidence": 0.0}, True
    except Exception as exc:
        log.warning("extraction.failed", title=item.get("title"), error=str(exc)[:300])
        return item, False

    merged = dict(item)
    for key in _EXTRACTABLE_FIELDS:
        value = data.get(key)
        if _is_empty(value):
            continue
        if _is_empty(merged.get(key)):
            merged[key] = value
    # Search/RSS titles are page titles ("Apply now: X | Site"); a structured source's
    # title is already clean, so only replace titles for items without a known type.
    if not item.get("type") and isinstance(data.get("title"), str) and data["title"].strip():
        merged["title"] = data["title"].strip()
    merged["expired"] = data.get("expired") is True
    return merged, True


# ---------------------------------------------------------------------------
# Full pipeline
# ---------------------------------------------------------------------------


ProgressCallback = Callable[[str, int, int], None]
"""Called as ``progress(phase, done, total)``; phases: collecting, evaluating, saving."""


async def run_scan(
    *,
    force: bool = False,
    cache_hours: int = 3,
    progress: ProgressCallback | None = None,
) -> dict[str, Any]:
    """Run a full opportunity scan.

    Returns a summary dict with counts, errors, and — when most LLM calls failed —
    ``degraded: True`` plus a human-readable ``degraded_reason``.
    """
    settings = get_settings()
    # Collecting needs search + LLM keys, never Telegram (that's only for delivery).
    settings.validate_runtime(require_telegram=False)
    profile = load_profile(settings.profile_path)
    if profile is None:
        return {"error": "Profile not found. Run `todaytech init` first."}

    # Check if we have a recent scan
    if not force:
        async with get_session() as session:
            last_scan = await get_last_scan(session)
            if last_scan and last_scan.started_at and last_scan.finished_at:
                age = _utcnow() - last_scan.started_at
                if age < timedelta(hours=cache_hours):
                    log.info("scan.cached", age_minutes=int(age.total_seconds() / 60))
                    return {
                        "cached": True,
                        "scan_id": last_scan.id,
                        "items_found": last_scan.items_found,
                    }

    llm = create_llm_client_from_settings(settings)
    today = date.today()
    # The CV (parsed once, cached) widens relevance matching; queries stay profile-only.
    scoring_profile = with_cv_skills(profile, await load_cv_profile(profile, llm))
    # Profile-derived queries first, then sources.yaml / pack queries; drop repeats.
    queries = list(
        dict.fromkeys(
            generate_queries(profile, today=today) + source_queries(settings, profile, today=today)
        )
    )
    log.info("scan.starting", query_count=len(queries), llm=llm.providers)

    # Record scan start
    async with get_session() as session:
        scan = ScanRow(started_at=_utcnow())
        session.add(scan)
        await session.commit()
        scan_id = scan.id

    errors: list[str] = []
    source_names: list[str] = []
    collectors: list[Any] = []
    unique_items: list[dict[str, Any]] = []
    new_count = 0
    extraction_failed = 0
    reused_count = 0
    filtered_count = 0
    pages_fetched = 0
    degraded_reason = ""

    try:
        # Collect from all sources
        collectors = get_all_collectors(settings)
        query_plan = assign_search_queries(collectors, queries)
        all_raw: list[dict[str, Any]] = []
        report = progress or (lambda phase, done, total: None)
        for index, collector in enumerate(collectors):
            report("collecting", index, len(collectors))
            try:
                items = await collector.safe_collect(query_plan.get(collector.name, queries))
                all_raw.extend(items)
                source_names.append(collector.name)
            except Exception as exc:
                errors.append(f"{collector.name}: {exc}")

        log.info("scan.collected", total_raw=len(all_raw), sources=len(source_names))

        # Deduplicate
        seen: dict[str, dict[str, Any]] = {}
        for item in all_raw:
            if not is_duplicate(item, seen):
                ext_id = generate_external_id(item)
                seen[ext_id] = item
                item["external_id"] = ext_id
                unique_items.append(item)

        log.info("scan.deduped", unique=len(unique_items), removed=len(all_raw) - len(unique_items))

        # Listings read successfully in the last few days are re-scored, not re-read.
        known = await _recently_extracted(i["external_id"] for i in unique_items)

        # LLM work runs in parallel (bounded); database writes stay sequential so SQLite
        # never sees concurrent writers.
        semaphore = asyncio.Semaphore(max(1, int(getattr(settings, "llm_concurrency", 4))))
        page_semaphore = asyncio.Semaphore(8)
        fetch_pages = bool(getattr(settings, "fetch_pages", True))

        evaluated = 0
        report("evaluating", 0, len(unique_items))

        async def _evaluate(item: dict[str, Any], client: Any) -> _Outcome:
            nonlocal evaluated
            prior = known.get(item["external_id"])
            try:
                if prior is None and fetch_pages and needs_page_text(item):
                    async with page_semaphore:
                        page_text = await fetch_page_text(client, item.get("source_url", ""))
                    if page_text:
                        item["raw_text"] = (
                            f"{item.get('raw_text') or ''}\n\nPAGE TEXT:\n{page_text}"
                        )
                        item["_page_fetched"] = True
                async with semaphore:
                    opp, extracted_ok, ext_id = await _evaluate_item(
                        item, scoring_profile, llm, today, known=prior
                    )
                if extracted_ok and prior is None and _not_an_opportunity(item, opp):
                    return _Outcome(filtered=True, page=bool(item.get("_page_fetched")))
                row = _opportunity_to_row_dict(opp, ext_id)
                row["extraction_ok"] = extracted_ok
                return _Outcome(
                    row=row,
                    ok=extracted_ok,
                    reused=prior is not None,
                    page=bool(item.get("_page_fetched")),
                )
            except Exception as exc:
                log.warning("scan.item_failed", title=item.get("title"), error=str(exc))
                return _Outcome(error=f"Item '{item.get('title', 'unknown')}': {exc}")
            finally:
                evaluated += 1
                report("evaluating", evaluated, len(unique_items))

        async with page_client() as client:
            results = await asyncio.gather(*(_evaluate(item, client) for item in unique_items))

        report("saving", 0, len(results))
        for outcome in results:
            reused_count += outcome.reused
            filtered_count += outcome.filtered
            pages_fetched += outcome.page
            if not outcome.ok and not outcome.filtered:
                extraction_failed += 1
            if outcome.error:
                errors.append(outcome.error)
            row_data = outcome.row
            if row_data is None:
                continue
            try:
                async with get_session() as session:
                    _, is_new = await upsert_opportunity(session, row_data)
                    await session.commit()
                    if is_new:
                        new_count += 1
            except Exception as exc:
                errors.append(f"Store '{row_data.get('title', 'unknown')}': {exc}")

        # Expire passed deadlines and age out listings no scan has seen in a while.
        async with get_session() as session:
            await refresh_lifecycle(session)
            await session.commit()

        degraded_reason = _degraded_reason(llm, extraction_failed, len(unique_items) - reused_count)
        if degraded_reason:
            log.error("scan.degraded", reason=degraded_reason)
            errors.insert(0, f"DEGRADED: {degraded_reason}")

    except Exception as exc:
        log.error("scan.crashed", error=str(exc))
        errors.insert(0, f"Scan crashed: {exc}")
        raise
    finally:
        # Always close the scan record, so a crash never leaves a scan "running" forever.
        async with get_session() as session:
            scan_row = await session.get(ScanRow, scan_id)
            if scan_row:
                scan_row.finished_at = _utcnow()
                scan_row.sources_used = json.dumps(source_names)
                scan_row.items_found = len(unique_items)
                scan_row.items_new = new_count
                scan_row.errors = json.dumps(errors[:20])
                await session.commit()

    summary = {
        "scan_id": scan_id,
        "items_found": len(unique_items),
        "items_new": new_count,
        "extraction_failed": extraction_failed,
        "reused": reused_count,
        "filtered_out": filtered_count,
        "pages_fetched": pages_fetched,
        "degraded": bool(degraded_reason),
        "degraded_reason": degraded_reason,
        "llm_disabled": dict(llm.stats.disabled),
        "sources": source_names,
        "errors": errors,
        "unhealthy_sources": [c.name for c in collectors if not c.health.is_healthy],
    }
    log.info("scan.complete", **{k: v for k, v in summary.items() if k != "errors"})
    return summary


def assign_search_queries(collectors: list[Any], queries: list[str]) -> dict[str, list[str]]:
    """Split queries round-robin across the configured search APIs.

    The search providers largely index the same web, so sending every query to every
    provider multiplies paid calls (40 queries × 3 providers = 120) for mostly
    duplicate results.  Each query goes to one provider; non-search collectors
    are not listed and keep receiving the full list.
    """
    from todaytech.collectors.search import SearchCollector

    search = [c for c in collectors if isinstance(c, SearchCollector)]
    plan: dict[str, list[str]] = {c.name: [] for c in search}
    for i, query in enumerate(queries):
        if search:
            plan[search[i % len(search)].name].append(query)
    return plan


async def _evaluate_item(
    item: dict[str, Any],
    profile: UserProfile,
    llm: LLMClient,
    today: date,
    *,
    known: OpportunityRow | None = None,
) -> tuple[Opportunity, bool, str]:
    """Extract, scam-check, eligibility-check and score one raw item.

    With ``known`` (a row whose details were extracted recently) the LLM extraction is
    skipped: the stored details are reused, refreshed with any structured fields the
    collector supplied this time, and only the judgement against the profile is redone.
    """
    if known is not None:
        extracted, extracted_ok = _merge_known(known, item), True
    else:
        extracted, extracted_ok = await extract_opportunity(item, llm, today=today)
    opp = _dict_to_opportunity(extracted)

    opp.is_scam, opp.scam_reason = check_scam(opp)

    if not extracted_ok:
        # Empty fields here mean "unknown", not "no restrictions" — never call it Eligible.
        verdict, reason = _rule_verdict_without_llm(opp, profile)
    elif extracted.get("expired") and not opp.deadline:
        verdict, reason = (
            EligibilityVerdict.NOT_ELIGIBLE,
            "Listing appears to be for a past cycle (no current deadline found)",
        )
    else:
        verdict, reason = await check_eligibility(opp, profile, llm)
        if reason == LLM_UNAVAILABLE_REASON and known is not None:
            verdict, reason = _prior_verdict(known) or (verdict, reason)
    opp.eligibility_verdict = verdict
    opp.eligibility_reason = reason

    if verdict != EligibilityVerdict.NOT_ELIGIBLE:
        opp.fit_score, opp.fit_reason = await compute_fit_score(
            opp,
            profile,
            llm,
            use_llm_relevance=False,  # heuristic for speed
        )

    return opp, extracted_ok, extracted.get("external_id", "")


# Reasons written by rules that have since been rewritten (country and level checks).
# Those are re-derived from the current rules, so an old "Not eligible" from them is
# never carried forward.
_RULE_REASON_PREFIXES = ("Restricted to ", "Requires ", "Only open to applicants from ")
_CARRIED_OVER = " (from the previous check; couldn't re-check just now)"


def _prior_verdict(known: OpportunityRow) -> tuple[EligibilityVerdict, str] | None:
    """The listing's earlier verdict, to keep when the AI check couldn't run this time.

    A quota error must not erase a judgement made when the AI was available.
    """
    reason = known.eligibility_reason or ""
    if not reason or reason == LLM_UNAVAILABLE_REASON:
        return None
    try:
        verdict = EligibilityVerdict(known.eligibility_verdict)
    except ValueError:
        return None
    if verdict == EligibilityVerdict.NOT_ELIGIBLE and reason.startswith(_RULE_REASON_PREFIXES):
        return None
    base = reason.split(_CARRIED_OVER)[0]  # don't stack the note on repeated failures
    return verdict, base + _CARRIED_OVER


REUSE_EXTRACTION_DAYS = 7
MIN_OPPORTUNITY_CONFIDENCE = 0.35


@dataclass
class _Outcome:
    row: dict[str, Any] | None = None
    ok: bool = False
    reused: bool = False
    filtered: bool = False
    page: bool = False
    error: str = ""


def needs_page_text(item: dict[str, Any]) -> bool:
    """Unstructured (search/RSS) items without a deadline: their page probably has one."""
    return (
        not item.get("type")
        and parse_date(item.get("deadline")) is None
        and should_fetch(item.get("source_url", ""))
    )


def _not_an_opportunity(item: dict[str, Any], opp: Opportunity) -> bool:
    """The LLM is confident this search/RSS result isn't an opportunity at all."""
    return not item.get("type") and opp.confidence < MIN_OPPORTUNITY_CONFIDENCE


async def _recently_extracted(external_ids: Any) -> dict[str, OpportunityRow]:
    ids = list(external_ids)
    if not ids:
        return {}
    cutoff = _utcnow() - timedelta(days=REUSE_EXTRACTION_DAYS)
    async with get_session() as session:
        result = await session.execute(
            select(OpportunityRow).where(
                OpportunityRow.external_id.in_(ids),
                OpportunityRow.extraction_ok.is_(True),
                OpportunityRow.last_seen >= cutoff,
            )
        )
        return {row.external_id: row for row in result.scalars()}


def row_to_item(row: OpportunityRow) -> dict[str, Any]:
    """A stored listing as a pipeline item dict."""
    try:
        countries = json.loads(row.countries_allowed or "[]")
    except ValueError:
        countries = []
    return {
        "external_id": row.external_id,
        "title": row.title,
        "type": row.type,
        "organizer": row.organizer,
        "deadline": row.deadline.isoformat() if row.deadline else None,
        "start_date": row.start_date.isoformat() if row.start_date else None,
        "location": row.location,
        "mode": row.mode,
        "cost": row.cost,
        "eligibility_text": row.eligibility_text,
        "countries_allowed": countries if isinstance(countries, list) else [],
        "level_required": row.level_required,
        "field_required": row.field_required,
        "reward": row.reward,
        "application_url": row.application_url,
        "source_url": row.source_url,
        "confidence": row.confidence,
        "source_name": row.source_name,
        "raw_text": row.raw_text,
    }


def _merge_known(row: OpportunityRow, item: dict[str, Any]) -> dict[str, Any]:
    merged = row_to_item(row)
    if item.get("type"):  # structured source: its fresh fields are authoritative
        for key, value in item.items():
            if key in ("title", "external_id") or _is_empty(value):
                continue
            if key in ("deadline", "start_date"):
                parsed = parse_date(value)
                if parsed is None:
                    continue
                value = parsed.isoformat()
            merged[key] = value
    merged["external_id"] = item.get("external_id") or row.external_id
    return merged


async def rescore_listings(*, profile: UserProfile | None = None) -> dict[str, int]:
    """Re-judge every active listing against the current profile, without collecting.

    Uses stored details; LLM calls happen only for eligibility text that needs a nuanced
    reading.  Run after editing profile.yaml.
    """
    settings = get_settings()
    profile = profile or load_profile(settings.profile_path)
    if profile is None:
        return {"error": 1}
    llm = create_llm_client_from_settings(settings)
    today = date.today()
    profile = with_cv_skills(profile, await load_cv_profile(profile, llm))
    async with get_session() as session:
        rows = list(
            (
                await session.execute(
                    select(OpportunityRow).where(OpportunityRow.status == "active")
                )
            ).scalars()
        )
    semaphore = asyncio.Semaphore(max(1, int(getattr(settings, "llm_concurrency", 4))))

    async def _one(row: OpportunityRow) -> dict[str, Any] | None:
        async with semaphore:
            try:
                opp, _, ext_id = await _evaluate_item(
                    row_to_item(row), profile, llm, today, known=row
                )
            except Exception as exc:
                log.warning("rescore.item_failed", title=row.title, error=str(exc))
                return None
        data = _opportunity_to_row_dict(opp, ext_id)
        data["extraction_ok"] = row.extraction_ok
        return data

    updated = 0
    for data in await asyncio.gather(*(_one(r) for r in rows)):
        if data is None:
            continue
        async with get_session() as session:
            await upsert_opportunity(session, data, touch=False)
            await session.commit()
        updated += 1
    return {"rescored": updated, "total": len(rows)}


def _rule_verdict_without_llm(
    opp: Opportunity, profile: UserProfile
) -> tuple[EligibilityVerdict, str]:
    verdict, reason = rule_check(opp, profile)
    if verdict == EligibilityVerdict.NOT_ELIGIBLE:
        return verdict, reason
    return (
        EligibilityVerdict.CHECK,
        "Details couldn't be extracted from this listing — check the page directly",
    )


def _degraded_reason(llm: LLMClient, extraction_failed: int, total: int) -> str:
    """Explain why this scan's data can't be trusted, or return '' if it can."""
    if total == 0:
        return ""
    stats = llm.stats
    dead = ", ".join(f"{name}: {why}" for name, why in stats.disabled.items())
    configured = {name for name, _ in llm.providers}
    if configured and configured <= set(stats.disabled):
        return f"Every LLM provider is unavailable ({dead}). Run `todaytech doctor`."
    if extraction_failed / total >= 0.5:
        msg = f"AI extraction failed for {extraction_failed} of {total} listings"
        return f"{msg} ({dead})." if dead else f"{msg}."
    return ""


def _utcnow() -> datetime:
    """Naive UTC timestamp, matching how the existing scan rows are stored."""
    return datetime.now(UTC).replace(tzinfo=None)


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _parse_date(val: Any) -> date | None:
    """Kept for backwards compatibility; see :func:`todaytech.core.dates.parse_date`."""
    return parse_date(val)


def _text(value: Any) -> str:
    """Coerce a scraped value to a string: sources often send null for empty fields."""
    if value is None:
        return ""
    if isinstance(value, list):
        return ", ".join(str(v) for v in value if v is not None)
    return str(value).strip()


def _number(value: Any, default: float) -> float:
    try:
        return float(value) if value not in (None, "") else default
    except (TypeError, ValueError):
        return default


def _countries(value: Any) -> list[str]:
    if isinstance(value, str):
        return [c.strip() for c in value.split(",") if c.strip()]
    if isinstance(value, list):
        return [str(c).strip() for c in value if c is not None and str(c).strip()]
    return []


def _dict_to_opportunity(data: dict[str, Any]) -> Opportunity:
    """Convert a raw dict to an Opportunity model."""
    opp_type = OpportunityType.OTHER
    type_str = _text(data.get("type")).lower() or "other"
    for t in OpportunityType:
        if t.value == type_str:
            opp_type = t
            break
    title = _text(data.get("title")) or "Unknown"
    # LLM fallback or extraction failure: ambassador programs are unambiguous from the title
    if opp_type == OpportunityType.OTHER and "ambassador" in title.lower():
        opp_type = OpportunityType.AMBASSADOR

    return Opportunity(
        title=title,
        type=opp_type,
        organizer=_text(data.get("organizer")),
        deadline=parse_date(data.get("deadline")),
        start_date=parse_date(data.get("start_date")),
        location=_text(data.get("location")),
        mode=_text(data.get("mode")),
        cost=_number(data.get("cost"), 0.0),
        eligibility_text=_text(data.get("eligibility_text")),
        countries_allowed=_countries(data.get("countries_allowed")),
        level_required=_text(data.get("level_required")),
        field_required=_text(data.get("field_required")),
        reward=_text(data.get("reward")),
        application_url=_text(data.get("application_url")),
        source_url=_text(data.get("source_url")),
        confidence=min(max(_number(data.get("confidence"), 0.5), 0.0), 1.0),
        source_name=_text(data.get("source_name")),
        raw_text=_text(data.get("raw_text")),
    )


def _opportunity_to_row_dict(opp: Opportunity, external_id: str) -> dict[str, Any]:
    """Convert Opportunity model to a flat dict for database insertion."""
    return {
        "external_id": external_id,
        "title": opp.title,
        "type": opp.type.value,
        "organizer": opp.organizer,
        "deadline": opp.deadline,
        "start_date": opp.start_date,
        "location": opp.location,
        "mode": opp.mode,
        "cost": opp.cost,
        "eligibility_text": opp.eligibility_text,
        "countries_allowed": json.dumps(opp.countries_allowed),
        "level_required": opp.level_required,
        "field_required": opp.field_required,
        "reward": opp.reward,
        "application_url": opp.application_url,
        "source_url": opp.source_url,
        "confidence": opp.confidence,
        "fit_score": opp.fit_score,
        "fit_reason": opp.fit_reason,
        "eligibility_verdict": opp.eligibility_verdict.value,
        "eligibility_reason": opp.eligibility_reason,
        "is_scam": opp.is_scam,
        "scam_reason": opp.scam_reason,
        "source_name": opp.source_name,
        "raw_text": opp.raw_text[:2000],
    }
