"""Database lifecycle: schema upgrade, legacy cleanup, expiry, and safe upserts."""

from __future__ import annotations

import sqlite3
from datetime import date, datetime, timedelta

from sqlalchemy import select

from todaytech.core.database import (
    OpportunityRow,
    get_session,
    init_db,
    refresh_lifecycle,
    upsert_opportunity,
)


def _old_schema_db(path) -> None:
    """A database as v0.1 left it: no status/extraction_ok columns, demo + junk rows."""
    con = sqlite3.connect(path)
    con.execute(
        """CREATE TABLE opportunities (
            id INTEGER PRIMARY KEY AUTOINCREMENT, external_id VARCHAR(256) UNIQUE,
            title VARCHAR(512), type VARCHAR(64), organizer VARCHAR(256) DEFAULT '',
            deadline DATE, start_date DATE, location VARCHAR(256) DEFAULT '',
            mode VARCHAR(32) DEFAULT '', cost FLOAT DEFAULT 0, eligibility_text TEXT DEFAULT '',
            countries_allowed TEXT DEFAULT '', level_required VARCHAR(64) DEFAULT '',
            field_required VARCHAR(128) DEFAULT '', reward TEXT DEFAULT '',
            application_url VARCHAR(1024) DEFAULT '', source_url VARCHAR(1024) DEFAULT '',
            confidence FLOAT DEFAULT 0, fit_score INTEGER DEFAULT 0, fit_reason TEXT DEFAULT '',
            eligibility_verdict VARCHAR(32) DEFAULT 'Check', eligibility_reason TEXT DEFAULT '',
            is_scam BOOLEAN DEFAULT 0, scam_reason TEXT DEFAULT '',
            source_name VARCHAR(128) DEFAULT '', raw_text TEXT DEFAULT '',
            first_seen DATETIME DEFAULT CURRENT_TIMESTAMP,
            last_seen DATETIME DEFAULT CURRENT_TIMESTAMP)"""
    )
    rows = [
        # fabricated demo row from the old seed
        ("7a49d10e9f8e7d6c", "ETHGlobal AI & Web3 Autonomous Hackathon", "hackathon",
         "ETHGlobal", "2026-10-25", "Devpost / ETHGlobal", "Eligible"),
        # unextracted search result stored as "Eligible"
        ("junk1", "Some page title | Site", "other", "", None, "tavily", "Eligible"),
        # a real platform listing
        ("real1", "Real Hackathon", "hackathon", "Org", "2099-01-01", "devpost", "Eligible"),
    ]  # fmt: skip
    con.executemany(
        "INSERT INTO opportunities (external_id, title, type, organizer, deadline, source_name,"
        " eligibility_verdict) VALUES (?, ?, ?, ?, ?, ?, ?)",
        rows,
    )
    con.commit()
    con.close()


async def _rows() -> dict[str, OpportunityRow]:
    async with get_session() as session:
        result = await session.execute(select(OpportunityRow))
        return {r.external_id: r for r in result.scalars()}


async def test_old_database_is_upgraded_and_cleaned(tmp_path):
    db = tmp_path / "old.db"
    _old_schema_db(db)
    await init_db(f"sqlite+aiosqlite:///{db.as_posix()}")

    rows = await _rows()
    assert "7a49d10e9f8e7d6c" not in rows  # fabricated demo listing deleted
    assert rows["junk1"].status == "stale"  # never-extracted row leaves the radar
    assert rows["junk1"].extraction_ok is False
    assert rows["junk1"].eligibility_verdict == "Check"
    assert rows["real1"].status == "active"


async def test_lifecycle_expires_and_ages_out(tmp_path):
    await init_db(f"sqlite+aiosqlite:///{(tmp_path / 'db.sqlite').as_posix()}")
    today = date.today()
    async with get_session() as session:
        for ext_id, deadline in (
            ("past", today - timedelta(days=1)),
            ("soon", today),
            ("nod", None),
        ):
            await upsert_opportunity(
                session,
                {"external_id": ext_id, "title": ext_id, "type": "grant", "deadline": deadline},
            )
        await session.commit()
        # "nod" (no deadline) was last seen a month ago
        nod = (
            await session.execute(select(OpportunityRow).where(OpportunityRow.external_id == "nod"))
        ).scalar_one()
        nod.last_seen = datetime.now() - timedelta(days=30)
        await session.commit()

        counts = await refresh_lifecycle(session)
        await session.commit()

    rows = await _rows()
    assert rows["past"].status == "expired"
    assert rows["soon"].status == "active"  # closes today: still open
    assert rows["nod"].status == "stale"
    assert counts["expired"] == 1 and counts["stale"] == 1


async def test_rescan_never_erases_known_details(tmp_path):
    await init_db(f"sqlite+aiosqlite:///{(tmp_path / 'db.sqlite').as_posix()}")
    deadline = date.today() + timedelta(days=30)
    good = {
        "external_id": "x",
        "title": "Fellowship",
        "type": "fellowship",
        "organizer": "Real Org",
        "deadline": deadline,
        "eligibility_verdict": "Eligible",
        "fit_score": 80,
        "extraction_ok": True,
    }
    failed_rescan = {
        "external_id": "x",
        "title": "Fellowship | Site",
        "type": "other",
        "organizer": "",
        "deadline": None,
        "eligibility_verdict": "Check",
        "fit_score": 30,
        "extraction_ok": False,
    }
    async with get_session() as session:
        await upsert_opportunity(session, good)
        await session.commit()
        row, is_new = await upsert_opportunity(session, failed_rescan)
        await session.commit()

    assert not is_new
    assert row.organizer == "Real Org" and row.deadline == deadline
    assert row.eligibility_verdict == "Eligible" and row.fit_score == 80
    assert row.status == "active"
