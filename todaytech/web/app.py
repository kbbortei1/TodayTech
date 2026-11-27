"""FastAPI web dashboard application for TodayTech.

Provides REST APIs and serves the editorial web interface.
"""

from __future__ import annotations

import json
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Any

import structlog
import yaml
from fastapi import BackgroundTasks, FastAPI, HTTPException, Query
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import HTMLResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel
from sqlalchemy import select

from todaytech.core.config import get_settings, load_profile
from todaytech.core.database import (
    ApplicationRow,
    OpportunityRow,
    UserStateRow,
    get_last_scan,
    get_opportunities,
    get_opportunity_by_id,
    get_session,
    init_db,
    set_user_state,
)
from todaytech.core.pipeline import run_scan

log = structlog.get_logger()

BASE_DIR = Path(__file__).resolve().parent
STATIC_DIR = BASE_DIR / "static"
TEMPLATES_DIR = BASE_DIR / "templates"


class StateUpdateRequest(BaseModel):
    status: str
    notes: str = ""


class ProfileUpdateRequest(BaseModel):
    name: str | None = None
    country: str | None = None
    level: str | None = None
    university: str | None = None
    field_of_study: str | None = None
    skills: list[str] | None = None
    interests: list[str] | None = None
    opportunity_types: list[str] | None = None


def create_app() -> FastAPI:
    """Create and configure the FastAPI web dashboard application."""
    app = FastAPI(
        title="TodayTech Radar",
        description="Personal Opportunity Radar Web Dashboard",
        version="0.1.0",
    )

    app.add_middleware(
        CORSMiddleware,
        allow_origins=["*"],
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*"],
    )

    # Static assets
    STATIC_DIR.mkdir(parents=True, exist_ok=True)
    TEMPLATES_DIR.mkdir(parents=True, exist_ok=True)
    app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")

    @app.on_event("startup")
    async def on_startup() -> None:
        settings = get_settings()
        await init_db(settings.database_url)

    @app.get("/", response_class=HTMLResponse)
    async def get_index() -> HTMLResponse:
        index_file = TEMPLATES_DIR / "index.html"
        if not index_file.exists():
            return HTMLResponse("<h1>TodayTech is loading... please check back shortly.</h1>")
        return HTMLResponse(index_file.read_text(encoding="utf-8"))

    @app.get("/api/stats")
    async def get_stats() -> dict[str, Any]:
        today = date.today()
        async with get_session() as session:
            opps = [o for o in await get_opportunities(session, limit=None) if not o.is_scam]
            saved = await session.execute(
                select(UserStateRow).where(UserStateRow.status == "saved")
            )
            saved_count = len(saved.scalars().all())

            drafting = await session.execute(
                select(UserStateRow).where(UserStateRow.status.in_(["drafting", "in_progress"]))
            )
            drafting_count = len(drafting.scalars().all())

            last_scan = await get_last_scan(session, finished_only=True)

        closing_soon_count = sum(
            1
            for o in opps
            if o.deadline and (o.deadline - today) <= timedelta(days=7) and o.deadline >= today
        )

        return {
            "total_opportunities": len(opps),
            "closing_soon_count": closing_soon_count,
            "saved_count": saved_count,
            "drafting_count": drafting_count,
            "last_scan": _iso(last_scan.finished_at) if last_scan else None,
            "last_scan_degraded": _scan_degraded_reason(last_scan),
            "scan_running": scan_state["running"],
        }

    @app.get("/api/opportunities")
    async def list_opportunities(
        type: str | None = Query(None),
        status: str | None = Query("radar"),  # radar, saved, in_progress, applied, all
        query: str | None = Query(None),
        min_score: int = Query(0),
        closing_soon: bool = Query(False),
        timeframe: str | None = Query(None),  # day, week, month, all
    ) -> list[dict[str, Any]]:
        today = date.today()
        # Every term must appear somewhere in the searchable fields ("google code" matches
        # "Google Summer of Code"). Filters run over all rows; the result cap applies after.
        terms = query.lower().split() if query else []
        async with get_session() as session:
            opps = await get_opportunities(
                session, type_filter=type, min_score=min_score, limit=None, include_inactive=True
            )

            user_states_stmt = select(UserStateRow)
            res = await session.execute(user_states_stmt)
            user_states = {row.opportunity_id: row.status for row in res.scalars().all()}

        results = []
        for opp in opps:
            if opp.is_scam:
                continue

            opp_status = user_states.get(opp.external_id, "radar")

            # The radar is for listings you can still act on; saved items stay visible
            # in the pipeline after they close so you can see what happened.
            if status == "radar" and opp.status != "active":
                continue

            # Status filter
            if (
                status == "saved"
                and opp_status != "saved"
                or status in ("in_progress", "drafting")
                and opp_status not in ("drafting", "in_progress")
                or status == "applied"
                and opp_status != "applied"
                or status == "pipeline"
                and opp_status not in ("saved", "in_progress", "drafting", "applied")
                or status == "radar"
                and opp_status == "ignored"
            ):
                continue

            # Closing soon filter
            if closing_soon:
                if (
                    not opp.deadline
                    or (opp.deadline - today) > timedelta(days=7)
                    or opp.deadline < today
                ):
                    continue

            # Timeframe filter: closing within the next 3 / 7 / 30 days (never past ones).
            horizon = _TIMEFRAME_DAYS.get(timeframe or "")
            if horizon is not None:
                if not opp.deadline or not 0 <= (opp.deadline - today).days <= horizon:
                    continue

            # Query search
            if terms:
                combined = " ".join(
                    field or ""
                    for field in (
                        opp.title,
                        opp.type,
                        opp.organizer,
                        opp.location,
                        opp.mode,
                        opp.field_required,
                        opp.reward,
                        opp.eligibility_text,
                        opp.source_name,
                        opp.fit_reason,
                    )
                ).lower()
                if not all(term in combined for term in terms):
                    continue

            days_left = (opp.deadline - today).days if opp.deadline else None

            results.append(
                {
                    "id": opp.external_id,
                    "title": opp.title,
                    "type": opp.type,
                    "organizer": opp.organizer or "Independent",
                    "deadline": opp.deadline.isoformat() if opp.deadline else None,
                    "days_left": days_left,
                    "mode": opp.mode or "Online",
                    "location": opp.location or "Global",
                    "cost": opp.cost,
                    "reward": opp.reward,
                    "eligibility_verdict": opp.eligibility_verdict,
                    "eligibility_reason": opp.eligibility_reason,
                    "fit_score": opp.fit_score,
                    "fit_reason": opp.fit_reason,
                    "application_url": opp.application_url or opp.source_url,
                    "source_name": opp.source_name,
                    "status": opp_status,
                    "listing_status": opp.status,
                    "details_extracted": opp.extraction_ok,
                    "first_seen": _iso(opp.first_seen),
                    "last_seen": _iso(opp.last_seen),
                }
            )
            if len(results) >= 100:
                break

        return results

    @app.get("/api/opportunity/{external_id}")
    async def get_opportunity(external_id: str) -> dict[str, Any]:
        async with get_session() as session:
            opp = await get_opportunity_by_id(session, external_id)
            if not opp:
                raise HTTPException(status_code=404, detail="Opportunity not found")

            user_state_res = await session.execute(
                select(UserStateRow).where(UserStateRow.opportunity_id == external_id)
            )
            user_state = user_state_res.scalar_one_or_none()

            app_res = await session.execute(
                select(ApplicationRow).where(ApplicationRow.opportunity_id == external_id)
            )
            app_row = app_res.scalar_one_or_none()

        today = date.today()
        days_left = (opp.deadline - today).days if opp.deadline else None

        return {
            "id": opp.external_id,
            "title": opp.title,
            "type": opp.type,
            "organizer": opp.organizer,
            "deadline": opp.deadline.isoformat() if opp.deadline else None,
            "days_left": days_left,
            "mode": opp.mode,
            "location": opp.location,
            "cost": opp.cost,
            "reward": opp.reward,
            "eligibility_text": opp.eligibility_text,
            "eligibility_verdict": opp.eligibility_verdict,
            "eligibility_reason": opp.eligibility_reason,
            "fit_score": opp.fit_score,
            "fit_reason": opp.fit_reason,
            "application_url": opp.application_url or opp.source_url,
            "source_name": opp.source_name,
            "listing_status": opp.status,
            "details_extracted": opp.extraction_ok,
            "first_seen": _iso(opp.first_seen),
            "last_seen": _iso(opp.last_seen),
            "status": user_state.status if user_state else "radar",
            "notes": user_state.notes if user_state else "",
            "has_drafts": app_row is not None,
            "drafts_dir": app_row.drafts_dir if app_row else "",
        }

    @app.post("/api/opportunity/{external_id}/state")
    async def update_opportunity_state(
        external_id: str, body: StateUpdateRequest
    ) -> dict[str, Any]:
        async with get_session() as session:
            opp = await get_opportunity_by_id(session, external_id)
            if not opp:
                raise HTTPException(status_code=404, detail="Opportunity not found")
            row = await set_user_state(session, external_id, body.status, notes=body.notes)
            await session.commit()
            return {"status": row.status, "opportunity_id": external_id}

    @app.post("/api/opportunity/{external_id}/apply")
    async def trigger_apply_assistant(external_id: str) -> dict[str, Any]:
        """Run the application assistant to generate tailored application drafts."""
        from todaytech.apply.assistant import run_application_assistant

        settings = get_settings()

        async with get_session() as session:
            opp = await get_opportunity_by_id(session, external_id)
            if not opp:
                raise HTTPException(status_code=404, detail="Opportunity not found")
            await set_user_state(session, external_id, "in_progress")
            await session.commit()

        # Run assistant
        result_text = await run_application_assistant(external_id, settings)

        return {
            "success": True,
            "opportunity_id": external_id,
            "summary": result_text,
        }

    async def _safe_scan() -> None:
        def progress(phase: str, done: int, total: int) -> None:
            scan_state.update(phase=phase, done=done, total=total)

        try:
            result = await run_scan(force=True, progress=progress)
            scan_state["result"] = {
                k: result.get(k)
                for k in (
                    "error",
                    "items_found",
                    "items_new",
                    "extraction_failed",
                    "degraded",
                    "degraded_reason",
                )
                if k in result
            }
        except Exception as exc:
            log.warning("web.scan_failed", error=str(exc))
            scan_state["result"] = {"error": str(exc)}
        finally:
            scan_state.update(running=False, finished_at=_now_iso(), phase="done")

    @app.post("/api/scan")
    async def trigger_scan(background_tasks: BackgroundTasks) -> dict[str, Any]:
        if scan_state["running"]:
            raise HTTPException(status_code=409, detail="A scan is already running")
        scan_state.update(
            running=True,
            started_at=_now_iso(),
            finished_at=None,
            phase="starting",
            done=0,
            total=0,
            result=None,
        )
        background_tasks.add_task(_safe_scan)
        return {"message": "Scan started", "status": dict(scan_state)}

    @app.get("/api/scan/status")
    async def get_scan_status() -> dict[str, Any]:
        return dict(scan_state)

    @app.get("/api/digest")
    async def get_daily_digest(timeframe: str = Query("day")) -> dict[str, Any]:
        """Generate and return today's editorial digest bulletin with closing soon & hot picks."""
        from todaytech.core.digest import format_digest

        today = date.today()
        async with get_session() as session:
            opportunities = await get_opportunities(session, limit=100)

        # Active unscammed opportunities
        valid_opps = [o for o in opportunities if not o.is_scam]

        # Calculate time window based on timeframe query
        max_days = 3 if timeframe == "day" else (7 if timeframe == "week" else 30)

        closing_soon = [
            o for o in valid_opps if o.deadline and 0 <= (o.deadline - today).days <= max_days
        ]
        closing_soon.sort(key=lambda o: o.deadline or date.max)

        # Top hot picks (ranked by fit score)
        hot_picks = sorted(
            (o for o in valid_opps if o.eligibility_verdict != "Not eligible"),
            key=lambda o: o.fit_score,
            reverse=True,
        )[:10]

        digest_markdown = format_digest(valid_opps[:20])

        def _format_item(o: OpportunityRow) -> dict[str, Any]:
            return {
                "id": o.external_id,
                "title": o.title,
                "type": o.type,
                "organizer": o.organizer or "Independent",
                "deadline": o.deadline.isoformat() if o.deadline else None,
                "days_left": (o.deadline - today).days if o.deadline else None,
                "fit_score": o.fit_score,
                "fit_reason": o.fit_reason or "Strong profile match",
                "reward": o.reward or "Recognition & Experience",
                "application_url": o.application_url or o.source_url,
                "location": o.location or "Global",
                "mode": o.mode or "Online",
            }

        return {
            "date": today.strftime("%B %d, %Y"),
            "timeframe": timeframe,
            "closing_soon": [_format_item(o) for o in closing_soon[:6]],
            "hot_picks": [_format_item(o) for o in hot_picks],
            "digest_markdown": digest_markdown,
        }

    @app.post("/api/digest/send-telegram")
    async def send_digest_telegram() -> dict[str, Any]:
        """Send the formatted daily digest to Telegram on demand."""
        import httpx

        from todaytech.core.digest import format_digest

        settings = get_settings()
        if not settings.telegram_bot_token or not settings.telegram_user_id:
            raise HTTPException(
                status_code=400,
                detail="Telegram bot token or user ID not configured in .env",
            )

        async with get_session() as session:
            opportunities = await get_opportunities(session, limit=50)

        if not opportunities:
            return {"success": False, "message": "No opportunities in database to send."}

        digest_text = format_digest(opportunities)
        url = f"https://api.telegram.org/bot{settings.telegram_bot_token}/sendMessage"
        async with httpx.AsyncClient(timeout=15) as client:
            resp = await client.post(
                url,
                json={
                    "chat_id": settings.telegram_user_id,
                    "text": digest_text,
                    "parse_mode": "Markdown",
                    "disable_web_page_preview": True,
                },
            )
            if resp.status_code == 200:
                return {"success": True, "message": "Digest sent to Telegram!"}
            raise HTTPException(
                status_code=502,
                detail=f"Telegram API error ({resp.status_code}): {resp.text}",
            )

    @app.get("/api/profile")
    async def get_user_profile() -> dict[str, Any]:
        settings = get_settings()
        profile = load_profile(settings.profile_path)
        if profile is None:
            # Fall back to example profile
            profile = load_profile(Path("profile.example.yaml"))

        if profile is None:
            return {
                "name": "Builder",
                "country": "Ghana",
                "level": "undergraduate",
                "year": 3,
                "university": "University",
                "field_of_study": "Computer Science",
                "skills": ["Python", "JavaScript", "AI"],
                "interests": ["Open Source", "Hackathons"],
                "opportunity_types": [
                    "hackathon",
                    "fellowship",
                    "scholarship",
                    "grant",
                    "internship",
                    "ambassador",
                ],
                "max_application_fee": 0.0,
            }

        return {
            "name": profile.name,
            "country": profile.country,
            "level": profile.level,
            "year": profile.year,
            "university": profile.university,
            "field_of_study": profile.field_of_study,
            "skills": profile.skills,
            "interests": profile.interests,
            "opportunity_types": profile.opportunity_types,
            "max_application_fee": profile.max_application_fee,
        }

    @app.post("/api/profile")
    async def save_user_profile(body: dict[str, Any]) -> dict[str, Any]:
        settings = get_settings()
        profile_file = settings.profile_path or Path("profile.yaml")

        existing_data: dict[str, Any] = {}
        if profile_file.exists():
            with open(profile_file, encoding="utf-8") as f:
                existing_data = yaml.safe_load(f) or {}
        elif Path("profile.example.yaml").exists():
            with open("profile.example.yaml", encoding="utf-8") as f:
                existing_data = yaml.safe_load(f) or {}

        existing_data.update(body)

        with open(profile_file, "w", encoding="utf-8") as f:
            yaml.safe_dump(existing_data, f, sort_keys=False)

        return {"success": True, "message": "Profile updated successfully"}

    return app


_TIMEFRAME_DAYS = {"day": 3, "week": 7, "month": 30}

# One scan at a time per server process; the UI polls /api/scan/status.
scan_state: dict[str, Any] = {
    "running": False,
    "started_at": None,
    "finished_at": None,
    "phase": "idle",
    "done": 0,
    "total": 0,
    "result": None,
}


def _now_iso() -> str:
    return datetime.now(UTC).isoformat()


def _iso(value: datetime | None) -> str | None:
    """Stored timestamps are naive UTC; mark them as such for the browser."""
    if value is None:
        return None
    return value.replace(tzinfo=UTC).isoformat() if value.tzinfo is None else value.isoformat()


def _scan_degraded_reason(scan: Any) -> str | None:
    """The DEGRADED note a scan recorded in its errors, if any."""
    if scan is None or not scan.errors:
        return None
    try:
        errors = json.loads(scan.errors)
    except ValueError:
        return None
    for err in errors:
        if isinstance(err, str) and err.startswith("DEGRADED: "):
            return err.removeprefix("DEGRADED: ")
    return None


app = create_app()
