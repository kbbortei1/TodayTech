"""SQLAlchemy async database layer with Alembic support."""

from __future__ import annotations

from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Any

import structlog
from sqlalchemy import (
    Boolean,
    DateTime,
    Float,
    Integer,
    String,
    Text,
    delete,
    func,
    inspect,
    or_,
    select,
    text,
    update,
)
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column

log = structlog.get_logger()

# ---------------------------------------------------------------------------
# Engine / Session factory (populated by init_db)
# ---------------------------------------------------------------------------

_engine = None
_session_factory: async_sessionmaker[AsyncSession] | None = None


class Base(DeclarativeBase):
    pass


# ---------------------------------------------------------------------------
# Tables
# ---------------------------------------------------------------------------


class OpportunityRow(Base):
    __tablename__ = "opportunities"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    external_id: Mapped[str] = mapped_column(String(256), unique=True, index=True)
    title: Mapped[str] = mapped_column(String(512))
    type: Mapped[str] = mapped_column(String(64), index=True)
    organizer: Mapped[str] = mapped_column(String(256), default="")
    deadline: Mapped[date | None] = mapped_column(nullable=True)
    start_date: Mapped[date | None] = mapped_column(nullable=True)
    location: Mapped[str] = mapped_column(String(256), default="")
    mode: Mapped[str] = mapped_column(String(32), default="")
    cost: Mapped[float] = mapped_column(Float, default=0)
    eligibility_text: Mapped[str] = mapped_column(Text, default="")
    countries_allowed: Mapped[str] = mapped_column(Text, default="")  # JSON list
    level_required: Mapped[str] = mapped_column(String(64), default="")
    field_required: Mapped[str] = mapped_column(String(128), default="")
    reward: Mapped[str] = mapped_column(Text, default="")
    application_url: Mapped[str] = mapped_column(String(1024), default="")
    source_url: Mapped[str] = mapped_column(String(1024), default="")
    confidence: Mapped[float] = mapped_column(Float, default=0.0)
    fit_score: Mapped[int] = mapped_column(Integer, default=0)
    fit_reason: Mapped[str] = mapped_column(Text, default="")
    eligibility_verdict: Mapped[str] = mapped_column(String(32), default="Check")
    eligibility_reason: Mapped[str] = mapped_column(Text, default="")
    is_scam: Mapped[bool] = mapped_column(Boolean, default=False)
    scam_reason: Mapped[str] = mapped_column(Text, default="")
    source_name: Mapped[str] = mapped_column(String(128), default="")
    raw_text: Mapped[str] = mapped_column(Text, default="")
    first_seen: Mapped[datetime] = mapped_column(DateTime, server_default=func.now())
    # Set explicitly when a scan sees the listing (no onupdate: a lifecycle or
    # status change must not make an old listing look freshly seen).
    last_seen: Mapped[datetime] = mapped_column(DateTime, server_default=func.now())
    # active | expired (deadline passed) | stale (not seen by a scan for a while)
    status: Mapped[str] = mapped_column(String(16), default="active", index=True)
    # Whether the LLM managed to read this listing's details on the last scan.
    extraction_ok: Mapped[bool] = mapped_column(Boolean, default=True)


class ScanRow(Base):
    __tablename__ = "scans"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    started_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now())
    finished_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    sources_used: Mapped[str] = mapped_column(Text, default="")  # JSON list
    items_found: Mapped[int] = mapped_column(Integer, default=0)
    items_new: Mapped[int] = mapped_column(Integer, default=0)
    errors: Mapped[str] = mapped_column(Text, default="")  # JSON list


class UserStateRow(Base):
    __tablename__ = "user_state"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    opportunity_id: Mapped[str] = mapped_column(String(256), index=True)
    status: Mapped[str] = mapped_column(String(32), default="saved")  # saved, ignored, applied
    notes: Mapped[str] = mapped_column(Text, default="")
    updated_at: Mapped[datetime] = mapped_column(
        DateTime, server_default=func.now(), onupdate=func.now()
    )


class ApplicationRow(Base):
    __tablename__ = "applications"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    opportunity_id: Mapped[str] = mapped_column(String(256), index=True)
    status: Mapped[str] = mapped_column(String(32), default="drafting")
    requirements_json: Mapped[str] = mapped_column(Text, default="")
    checklist_json: Mapped[str] = mapped_column(Text, default="")
    drafts_dir: Mapped[str] = mapped_column(String(512), default="")
    created_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(
        DateTime, server_default=func.now(), onupdate=func.now()
    )


class ReminderRow(Base):
    __tablename__ = "reminders"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    opportunity_id: Mapped[str] = mapped_column(String(256), index=True)
    remind_at: Mapped[datetime] = mapped_column(DateTime, index=True)
    message: Mapped[str] = mapped_column(Text, default="")
    sent: Mapped[bool] = mapped_column(Boolean, default=False)


class SourceRow(Base):
    __tablename__ = "sources"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    name: Mapped[str] = mapped_column(String(256), unique=True)
    type: Mapped[str] = mapped_column(String(64))
    value: Mapped[str] = mapped_column(String(1024))
    enabled: Mapped[bool] = mapped_column(Boolean, default=True)
    last_checked: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    last_error: Mapped[str] = mapped_column(Text, default="")
    consecutive_failures: Mapped[int] = mapped_column(Integer, default=0)


# ---------------------------------------------------------------------------
# Init
# ---------------------------------------------------------------------------


async def init_db(database_url: str) -> None:
    """Create engine, session factory, and all tables."""
    global _engine, _session_factory

    # Ensure data/ dir exists for SQLite
    if "sqlite" in database_url:
        Path("data").mkdir(parents=True, exist_ok=True)

    _engine = create_async_engine(database_url, echo=False)
    _session_factory = async_sessionmaker(_engine, expire_on_commit=False)

    async with _engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
        await conn.run_sync(_upgrade_schema)

    async with get_session() as session:
        await remove_legacy_demo_rows(session)
        await refresh_lifecycle(session)
        await session.commit()

    log.info("database.initialized", url=database_url.split("://")[0] + "://***")


# Columns added after the first release, with the SQL default for existing rows.
# create_all() never alters existing tables, so these are added in place.
_ADDED_COLUMNS: dict[str, dict[str, str]] = {
    "opportunities": {
        "status": "VARCHAR(16) NOT NULL DEFAULT 'active'",
        "extraction_ok": "BOOLEAN NOT NULL DEFAULT TRUE",
    },
}


def _upgrade_schema(conn: Any) -> None:
    """Add missing columns to databases created by older versions (SQLite and Postgres)."""
    inspector = inspect(conn)
    for table, columns in _ADDED_COLUMNS.items():
        existing = {c["name"] for c in inspector.get_columns(table)}
        added = [name for name in columns if name not in existing]
        for name in added:
            conn.execute(text(f"ALTER TABLE {table} ADD COLUMN {name} {columns[name]}"))
        if table == "opportunities" and "extraction_ok" in added:
            _mark_unextracted_legacy_rows(conn)
        if added:
            log.info("database.upgraded", table=table, added=added)


def _mark_unextracted_legacy_rows(conn: Any) -> None:
    """Rows stored while LLM extraction was broken have no details and a bogus "Eligible".

    Mark them stale so they leave the radar; the next scan that finds them again
    re-extracts them and brings them back as active.
    """
    conn.execute(
        text(
            "UPDATE opportunities SET extraction_ok = FALSE, status = 'stale', "
            "eligibility_verdict = 'Check', "
            "eligibility_reason = 'Saved before details could be extracted — rescan to refresh' "
            "WHERE type = 'other' AND COALESCE(organizer, '') = '' "
            "AND COALESCE(eligibility_text, '') = '' AND deadline IS NULL"
        )
    )


# Invented listings that older versions inserted into empty databases as "demo" data.
_LEGACY_DEMO_IDS = (
    "c8f1e29a1b2c3d4e",
    "7a49d10e9f8e7d6c",
    "3f8a02bd5e6f7a8b",
    "119cb4524a3b2c1d",
    "55d31ca98b7c6d5e",
    "d41c7b2e9a0f5c63",
)
_LEGACY_DEMO_SOURCES = (
    "Google Open Source",
    "Devpost / ETHGlobal",
    "Mozilla Grants",
    "Mastercard Foundation",
    "Outreachy",
    "GitHub Education",
)


async def remove_legacy_demo_rows(session: AsyncSession) -> int:
    """Delete the fabricated sample listings (matched on both id and source name)."""
    result = await session.execute(
        delete(OpportunityRow).where(
            OpportunityRow.external_id.in_(_LEGACY_DEMO_IDS),
            OpportunityRow.source_name.in_(_LEGACY_DEMO_SOURCES),
        )
    )
    removed = int(getattr(result, "rowcount", 0) or 0)
    if removed:
        log.info("database.demo_rows_removed", count=removed)
    return removed


STALE_AFTER_DAYS = 21


async def refresh_lifecycle(
    session: AsyncSession,
    *,
    today: date | None = None,
    stale_after_days: int = STALE_AFTER_DAYS,
) -> dict[str, int]:
    """Recompute each listing's status from its deadline and when a scan last saw it.

    * deadline in the past                            -> expired
    * no deadline and unseen for ``stale_after_days`` -> stale
    * an "expired" row whose deadline moved forward   -> active again
    """
    today = today or date.today()
    cutoff = datetime.now(UTC).replace(tzinfo=None) - timedelta(days=stale_after_days)
    rows = OpportunityRow
    expired = await session.execute(
        update(rows)
        .where(rows.deadline.is_not(None), rows.deadline < today, rows.status != "expired")
        .values(status="expired")
    )
    stale = await session.execute(
        update(rows)
        .where(rows.deadline.is_(None), rows.last_seen < cutoff, rows.status == "active")
        .values(status="stale")
    )
    revived = await session.execute(
        update(rows)
        .where(
            rows.status == "expired",
            or_(rows.deadline.is_(None), rows.deadline >= today),
        )
        .values(status="active")
    )
    counts = {
        "expired": int(getattr(expired, "rowcount", 0) or 0),
        "stale": int(getattr(stale, "rowcount", 0) or 0),
        "revived": int(getattr(revived, "rowcount", 0) or 0),
    }
    if any(counts.values()):
        log.info("database.lifecycle", **counts)
    return counts


def get_session() -> AsyncSession:
    """Return a new async session."""
    if _session_factory is None:
        raise RuntimeError("Database not initialized — call init_db() first.")
    return _session_factory()


# ---------------------------------------------------------------------------
# CRUD helpers
# ---------------------------------------------------------------------------


async def upsert_opportunity(
    session: AsyncSession, data: dict, *, touch: bool = True
) -> tuple[OpportunityRow, bool]:
    """Insert or update an opportunity.  Returns (row, is_new)."""
    ext_id = data.get("external_id", "")
    stmt = select(OpportunityRow).where(OpportunityRow.external_id == ext_id)
    result = await session.execute(stmt)
    row = result.scalar_one_or_none()

    now = datetime.now(UTC).replace(tzinfo=None)

    if row is None:
        row = OpportunityRow(**{**data, "last_seen": now, "status": data.get("status", "active")})
        session.add(row)
        await session.flush()
        return row, True

    # A rescan whose extraction failed must not wipe what an earlier scan learned.
    keep_enrichment = data.get("extraction_ok") is False and row.extraction_ok
    for key, value in data.items():
        if key in ("id", "first_seen", "external_id"):
            continue
        if keep_enrichment and key in _ENRICHED_FIELDS:
            continue
        if key in _CONTENT_FIELDS and _blank(value) and not _blank(getattr(row, key)):
            continue  # never replace known details with an empty value
        setattr(row, key, value)
    if touch:  # a scan saw it; rescoring alone doesn't count
        row.last_seen = now
        row.status = "active"
    await session.flush()
    return row, False


# Facts about the listing: an empty new value never overwrites a known one.
_CONTENT_FIELDS = frozenset(
    {
        "organizer",
        "deadline",
        "start_date",
        "location",
        "mode",
        "eligibility_text",
        "countries_allowed",
        "level_required",
        "field_required",
        "reward",
        "application_url",
    }
)
# Judgements that depend on a successful extraction.
_ENRICHED_FIELDS = _CONTENT_FIELDS | {
    "type",
    "title",
    "fit_score",
    "fit_reason",
    "eligibility_verdict",
    "eligibility_reason",
    "confidence",
    "extraction_ok",
}


def _blank(value: object) -> bool:
    return value is None or value == "" or value == "[]" or value == []


async def get_opportunity_by_id(session: AsyncSession, external_id: str) -> OpportunityRow | None:
    """Fetch a single opportunity by external ID."""
    stmt = select(OpportunityRow).where(OpportunityRow.external_id == external_id)
    result = await session.execute(stmt)
    return result.scalar_one_or_none()


async def get_opportunities(
    session: AsyncSession,
    *,
    type_filter: str | None = None,
    min_score: int = 0,
    limit: int | None = 50,
    include_inactive: bool = False,
) -> list[OpportunityRow]:
    """Fetch opportunities, best fit first. ``limit=None`` returns all rows.

    Expired and stale listings are left out unless ``include_inactive`` is set
    (the pipeline view needs them, so a saved item that closed stays visible).
    """
    stmt = select(OpportunityRow).order_by(OpportunityRow.fit_score.desc())
    if not include_inactive:
        stmt = stmt.where(OpportunityRow.status == "active")
    if type_filter:
        stmt = stmt.where(OpportunityRow.type == type_filter)
    if min_score > 0:
        stmt = stmt.where(OpportunityRow.fit_score >= min_score)
    if limit is not None:
        stmt = stmt.limit(limit)
    result = await session.execute(stmt)
    return list(result.scalars().all())


async def set_user_state(
    session: AsyncSession,
    opportunity_id: str,
    status: str,
    notes: str = "",
) -> UserStateRow:
    """Save, ignore, or update status of an opportunity."""
    stmt = select(UserStateRow).where(UserStateRow.opportunity_id == opportunity_id)
    result = await session.execute(stmt)
    row = result.scalar_one_or_none()
    if row is None:
        row = UserStateRow(opportunity_id=opportunity_id, status=status, notes=notes)
        session.add(row)
    else:
        row.status = status
        if notes:
            row.notes = notes
    await session.flush()
    return row


async def get_saved_opportunities(session: AsyncSession) -> list[UserStateRow]:
    """Get all saved opportunities."""
    stmt = select(UserStateRow).where(UserStateRow.status == "saved")
    result = await session.execute(stmt)
    return list(result.scalars().all())


async def get_last_scan(session: AsyncSession, *, finished_only: bool = False) -> ScanRow | None:
    """Get the most recent scan (optionally only one that ran to completion)."""
    stmt = select(ScanRow).order_by(ScanRow.started_at.desc()).limit(1)
    if finished_only:
        stmt = stmt.where(ScanRow.finished_at.is_not(None))
    result = await session.execute(stmt)
    return result.scalar_one_or_none()
