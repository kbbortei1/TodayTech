"""FastAPI web dashboard application for TodayTech.

Provides REST APIs and serves the editorial web interface.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Any

import structlog
import yaml
from fastapi import BackgroundTasks, FastAPI, HTTPException, Query, Request, Response
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse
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
from todaytech.core.eligibility import fits_profile, hidden_reason
from todaytech.core.models import UserProfile
from todaytech.core.pipeline import run_scan

log = structlog.get_logger()

BASE_DIR = Path(__file__).resolve().parent
STATIC_DIR = BASE_DIR / "static"
TEMPLATES_DIR = BASE_DIR / "templates"


# Pipeline states the dashboard uses (kanban: Saved → Drafting → Submitted → result).
USER_STATUSES = (
    "radar",
    "saved",
    "in_progress",
    "applied",
    "accepted",
    "rejected",
    "ignored",
)
PIPELINE_STATUSES = ("saved", "in_progress", "drafting", "applied", "accepted", "rejected")


class StateUpdateRequest(BaseModel):
    status: str
    notes: str = ""


class NotesUpdateRequest(BaseModel):
    notes: str


class ProfileUpdateRequest(BaseModel):
    name: str | None = None
    country: str | None = None
    citizenship: list[str] | None = None
    level: str | None = None
    year: int | None = None
    university: str | None = None
    field_of_study: str | None = None
    skills: list[str] | None = None
    interests: list[str] | None = None
    causes: list[str] | None = None
    opportunity_types: list[str] | None = None
    max_application_fee: float | None = None


_UNSAFE_METHODS = {"POST", "PUT", "PATCH", "DELETE"}
_MAX_CV_BYTES = 10 * 1024 * 1024


def create_app() -> FastAPI:
    """Create and configure the FastAPI web dashboard application."""
    app = FastAPI(
        title="TodayTech Radar",
        description="Personal Opportunity Radar Web Dashboard",
        version="0.1.0",
    )

    # No CORS middleware: the dashboard is served from this same origin, and the API
    # holds personal data (profile, CV), so other websites must not be able to read it.
    # Browsers send Origin on cross-site writes; refuse those (CSRF protection).
    @app.middleware("http")
    async def same_origin_writes_only(request: Request, call_next: Any) -> Any:
        origin = request.headers.get("origin")
        if request.method in _UNSAFE_METHODS and origin:
            host = request.headers.get("host", "")
            if origin.split("://", 1)[-1].rstrip("/") != host:
                return JSONResponse(
                    {"detail": "Cross-origin requests are not allowed"}, status_code=403
                )
        return await call_next(request)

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
            all_opps = [o for o in await get_opportunities(session, limit=None) if not o.is_scam]
            profile = _current_profile()
            opps = [o for o in all_opps if fits_profile(o, profile)]
            # Only states whose listing still exists (deleted rows can leave states behind).
            states = (
                await session.execute(
                    select(UserStateRow.status).join(
                        OpportunityRow, OpportunityRow.external_id == UserStateRow.opportunity_id
                    )
                )
            ).scalars()
            status_list = list(states)
            saved_count = sum(1 for st in status_list if st == "saved")
            drafting_count = sum(1 for st in status_list if st in ("drafting", "in_progress"))

            last_scan = await get_last_scan(session, finished_only=True)

        closing_soon_count = sum(
            1
            for o in opps
            if o.deadline and (o.deadline - today) <= timedelta(days=7) and o.deadline >= today
        )

        return {
            "total_opportunities": len(opps),
            "hidden_by_profile": len(all_opps) - len(opps),
            "closing_soon_count": closing_soon_count,
            "saved_count": saved_count,
            "drafting_count": drafting_count,
            "last_scan": _iso(last_scan.finished_at) if last_scan else None,
            "last_scan_degraded": _scan_degraded_reason(last_scan),
            "scan_running": scan_state["running"],
        }

    @app.get("/api/opportunities")
    async def list_opportunities(
        response: Response,
        type: str | None = Query(None),  # one type, or comma-separated types
        status: str | None = Query("radar"),  # radar, pipeline, saved, in_progress, applied, all
        query: str | None = Query(None),
        min_score: int = Query(0),
        closing_soon: bool = Query(False),
        timeframe: str | None = Query(None),  # day, week, month, all
        verdict: str | None = Query(None),  # comma-separated eligibility verdicts
        mode: str | None = Query(None),  # comma-separated: online, in-person, hybrid, unspecified
        source: str | None = Query(None),  # comma-separated source names
        hide_unverified: bool = Query(False),
        show_hidden: bool = Query(False),  # include listings that don't fit your profile
        sort: str = Query("match"),  # match, deadline, newest
        limit: int = Query(100, ge=1, le=500),
        offset: int = Query(0, ge=0),
    ) -> list[dict[str, Any]]:
        filters = _Filters.parse(
            type=type,
            status=status,
            query=query,
            min_score=min_score,
            closing_soon=closing_soon,
            timeframe=timeframe,
            verdict=verdict,
            mode=mode,
            source=source,
            hide_unverified=hide_unverified,
            profile=_current_profile(),
            show_hidden=show_hidden,
        )
        opps, user_states = await _load_listings()
        matching = [o for o in opps if filters.matches(o, user_states.get(o.external_id, "radar"))]
        _sort_listings(matching, sort)
        response.headers["X-Total-Count"] = str(len(matching))
        today = date.today()
        return [
            _listing_json(o, user_states.get(o.external_id, "radar"), today, filters.profile)
            for o in matching[offset : offset + limit]
        ]

    @app.get("/api/facets")
    async def get_facets(
        status: str = Query("radar"), show_hidden: bool = Query(False)
    ) -> dict[str, Any]:
        """Counts per type, verdict, format and source, for the filter sidebar."""
        profile = _current_profile()
        filters = _Filters.parse(status=status, profile=profile, show_hidden=show_hidden)
        everything = _Filters.parse(status=status, profile=profile, show_hidden=True)
        opps, user_states = await _load_listings()
        visible = [o for o in opps if filters.matches(o, user_states.get(o.external_id, "radar"))]
        hidden: dict[str, int] = {}
        for o in opps:
            reason = hidden_reason(o, profile)
            if reason and everything.matches(o, user_states.get(o.external_id, "radar")):
                hidden[reason] = hidden.get(reason, 0) + 1
        counts: dict[str, dict[str, int]] = {"type": {}, "verdict": {}, "mode": {}, "source": {}}
        for o in visible:
            for key, value in (
                ("type", o.type),
                ("verdict", o.eligibility_verdict),
                ("mode", _mode_key(o.mode)),
                ("source", _source_key(o.source_name)),
            ):
                counts[key][value] = counts[key].get(value, 0) + 1
        return {
            "total": len(visible),
            "hidden": sum(hidden.values()) if status == "radar" else 0,
            "hidden_reasons": hidden if status == "radar" else {},
            **counts,
        }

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
            app_row = app_res.scalars().first()  # older versions could store duplicates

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
            "countries_allowed": _json_list(opp.countries_allowed),
            "level_required": opp.level_required,
            "field_required": opp.field_required,
            "source_name": opp.source_name,
            "listing_status": opp.status,
            "hidden_reason": hidden_reason(opp, _current_profile()),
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
        if body.status not in USER_STATUSES and body.status != "drafting":
            raise HTTPException(status_code=422, detail=f"Unknown status {body.status!r}")
        async with get_session() as session:
            opp = await get_opportunity_by_id(session, external_id)
            if not opp:
                raise HTTPException(status_code=404, detail="Opportunity not found")
            row = await set_user_state(session, external_id, body.status, notes=body.notes)
            await session.commit()
            return {"status": row.status, "opportunity_id": external_id}

    @app.post("/api/opportunity/{external_id}/notes")
    async def update_opportunity_notes(
        external_id: str, body: NotesUpdateRequest
    ) -> dict[str, Any]:
        """Replace the notes for a listing (an empty string clears them)."""
        async with get_session() as session:
            if not await get_opportunity_by_id(session, external_id):
                raise HTTPException(status_code=404, detail="Opportunity not found")
            row = (
                await session.execute(
                    select(UserStateRow).where(UserStateRow.opportunity_id == external_id)
                )
            ).scalar_one_or_none()
            if row is None:
                row = UserStateRow(opportunity_id=external_id, status="radar", notes="")
                session.add(row)
            row.notes = body.notes[:20_000]
            await session.commit()
        return {"success": True}

    @app.post("/api/opportunity/{external_id}/apply")
    async def trigger_apply_assistant(external_id: str) -> dict[str, Any]:
        """Run the application assistant to generate tailored application drafts."""
        from todaytech.apply.assistant import ApplicationPack, prepare_application, read_pack

        settings = get_settings()

        async with get_session() as session:
            opp = await get_opportunity_by_id(session, external_id)
            if not opp:
                raise HTTPException(status_code=404, detail="Opportunity not found")
            await set_user_state(session, external_id, "in_progress")
            await session.commit()

        result = await prepare_application(external_id, settings)
        if not isinstance(result, ApplicationPack):
            raise HTTPException(status_code=400, detail=result)
        return {
            "success": True,
            "opportunity_id": external_id,
            "summary": result.summary,
            "pack": read_pack(external_id),
        }

    @app.get("/api/opportunity/{external_id}/drafts")
    async def get_drafts(external_id: str) -> dict[str, Any]:
        """Previously generated application materials, with their Markdown content."""
        from todaytech.apply.assistant import read_pack

        return {"pack": read_pack(external_id)}

    @app.get("/api/opportunity/{external_id}/drafts/{name}.docx")
    async def download_draft(external_id: str, name: str) -> FileResponse:
        from todaytech.apply.assistant import drafts_dir_for, read_pack

        pack = read_pack(external_id) or {}
        known = {f["name"] for f in pack.get("files", []) if f.get("has_docx")}
        if name not in known:  # only files the manifest lists: no path traversal
            raise HTTPException(status_code=404, detail="Draft not found")
        path = drafts_dir_for(external_id) / f"{name}.docx"
        if not path.exists():
            raise HTTPException(status_code=404, detail="Draft not found")
        return FileResponse(
            path,
            filename=f"{name}.docx",
            media_type="application/vnd.openxmlformats-officedocument.wordprocessingml.document",
        )

    # ── CV ────────────────────────────────────────────────────────────────

    @app.get("/api/cv")
    async def get_cv() -> dict[str, Any]:
        from todaytech.apply.cv import cached_cv_profile, read_cache

        profile = load_profile(get_settings().profile_path)
        cv_path = Path(profile.cv_path) if profile and profile.cv_path else None
        if cv_path is None or not cv_path.is_file():
            return {"configured": False}
        parsed = cached_cv_profile(profile)
        cache = read_cache() or {}
        return {
            "configured": True,
            "filename": cv_path.name,
            "parsed": parsed is not None,
            "parsed_at": cache.get("parsed_at") if parsed else None,
            "profile": parsed.model_dump() if parsed else None,
        }

    @app.post("/api/cv")
    async def upload_cv(request: Request, filename: str = Query(...)) -> dict[str, Any]:
        """Upload a CV as the raw request body (PDF, DOCX, Markdown or text)."""
        from todaytech.apply.cv import load_cv_profile, set_profile_cv_path, store_uploaded_cv
        from todaytech.core.llm import create_llm_client_from_settings

        body = await request.body()
        if not body:
            raise HTTPException(status_code=400, detail="Empty file")
        if len(body) > _MAX_CV_BYTES:
            raise HTTPException(status_code=413, detail="CV is larger than 10 MB")
        try:
            path = store_uploaded_cv(filename, body)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

        settings = get_settings()
        set_profile_cv_path(settings.profile_path, path.as_posix())
        profile = load_profile(settings.profile_path)
        parsed = await load_cv_profile(profile, create_llm_client_from_settings(settings))
        return {
            "success": True,
            "filename": path.name,
            "parsed": parsed is not None,
            "profile": parsed.model_dump() if parsed else None,
            "message": "CV saved and read"
            if parsed
            else "CV saved, but it couldn't be read yet (AI unavailable or no text found)",
        }

    @app.delete("/api/cv")
    async def delete_cv() -> dict[str, Any]:
        from todaytech.apply.cv import remove_cv, set_profile_cv_path

        remove_cv()
        set_profile_cv_path(get_settings().profile_path, "")
        return {"success": True}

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

    async def _safe_rescore() -> None:
        from todaytech.core.pipeline import rescore_listings

        try:
            result = await rescore_listings()
            scan_state["result"] = {"rescored": result.get("rescored", 0)}
        except Exception as exc:
            log.warning("web.rescore_failed", error=str(exc))
            scan_state["result"] = {"error": str(exc)}
        finally:
            scan_state.update(running=False, finished_at=_now_iso(), phase="done")

    @app.post("/api/rescore")
    async def trigger_rescore(background_tasks: BackgroundTasks) -> dict[str, Any]:
        """Re-judge stored listings against the current profile (shares the scan lock)."""
        if scan_state["running"]:
            raise HTTPException(status_code=409, detail="A scan is already running")
        scan_state.update(
            running=True,
            started_at=_now_iso(),
            finished_at=None,
            phase="rescoring",
            done=0,
            total=0,
            result=None,
        )
        background_tasks.add_task(_safe_rescore)
        return {"message": "Re-scoring started", "status": dict(scan_state)}

    @app.get("/api/scan/status")
    async def get_scan_status() -> dict[str, Any]:
        return dict(scan_state)

    @app.get("/api/digest")
    async def get_daily_digest(timeframe: str = Query("day")) -> dict[str, Any]:
        """Generate and return today's editorial digest bulletin with closing soon & hot picks."""
        from todaytech.core.digest import format_digest

        today = date.today()
        async with get_session() as session:
            # All current listings: "closing soon" must not be limited to the best scorers.
            opportunities = await get_opportunities(session, limit=None)

        # Active unscammed opportunities
        valid_opps = [o for o in opportunities if not o.is_scam]
        profile = _current_profile()
        fitting = [o for o in valid_opps if fits_profile(o, profile)]

        # Calculate time window based on timeframe query
        max_days = 3 if timeframe == "day" else (7 if timeframe == "week" else 30)

        closing_soon = [
            o for o in fitting if o.deadline and 0 <= (o.deadline - today).days <= max_days
        ]
        closing_soon.sort(key=lambda o: o.deadline or date.max)

        # Top hot picks (ranked by fit score)
        hot_picks = sorted(fitting, key=lambda o: o.fit_score, reverse=True)[:10]

        digest_markdown = format_digest(valid_opps, profile=profile)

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
        from todaytech.core.digest import format_digest
        from todaytech.core.notify import send_telegram

        settings = get_settings()
        if not settings.telegram_bot_token or not settings.telegram_user_id:
            raise HTTPException(
                status_code=400,
                detail="Telegram bot token or user ID not configured in .env",
            )

        async with get_session() as session:
            opportunities = await get_opportunities(session, limit=None)

        if not opportunities:
            return {"success": False, "message": "No opportunities in database to send."}

        ok, message = await send_telegram(
            settings.telegram_bot_token,
            settings.telegram_user_id,
            format_digest([o for o in opportunities if not o.is_scam], profile=_current_profile()),
        )
        if not ok:
            raise HTTPException(status_code=502, detail=message)
        return {"success": True, "message": message}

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
            "citizenship": profile.citizenship,
            "causes": profile.causes,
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
    async def save_user_profile(update: ProfileUpdateRequest) -> dict[str, Any]:
        settings = get_settings()
        profile_file = settings.profile_path or Path("profile.yaml")

        existing_data: dict[str, Any] = {}
        if profile_file.exists():
            with open(profile_file, encoding="utf-8") as f:
                existing_data = yaml.safe_load(f) or {}
        elif Path("profile.example.yaml").exists():
            with open("profile.example.yaml", encoding="utf-8") as f:
                existing_data = yaml.safe_load(f) or {}

        # Only the fields the form edits; anything else in profile.yaml is kept as is.
        existing_data.update(update.model_dump(exclude_none=True))

        with open(profile_file, "w", encoding="utf-8") as f:
            yaml.safe_dump(existing_data, f, sort_keys=False)

        return {"success": True, "message": "Profile updated successfully"}

    return app


_TIMEFRAME_DAYS = {"day": 3, "week": 7, "month": 30}


def _csv(value: str | None) -> set[str]:
    return {v.strip().lower() for v in (value or "").split(",") if v.strip()}


def _mode_key(mode: str | None) -> str:
    """Collapse the free-text modes sources and the LLM produce into four buckets."""
    m = (mode or "").lower()
    if "hybrid" in m:
        return "hybrid"
    if any(w in m for w in ("online", "virtual", "remote", "digital")):
        return "online"
    if any(w in m for w in ("person", "physical", "onsite", "on-site")):
        return "in-person"
    return "unspecified"


def _source_key(source: str | None) -> str:
    """Group "rss:Feed Name" sources under their feed name; keep others as is."""
    name = source or "unknown"
    return name.split(":", 1)[1].strip() if name.startswith("rss:") else name


def _json_list(raw: str | None) -> list[str]:
    try:
        value = json.loads(raw or "[]")
    except ValueError:
        return []
    return [str(v) for v in value] if isinstance(value, list) else []


@dataclass
class _Filters:
    """The listing filters, shared by /api/opportunities and /api/facets."""

    types: set[str]
    status: str
    terms: list[str]
    min_score: int
    closing_soon: bool
    horizon: int | None
    verdicts: set[str]
    modes: set[str]
    sources: set[str]
    hide_unverified: bool
    today: date
    profile: UserProfile | None = None
    show_hidden: bool = False

    @classmethod
    def parse(
        cls,
        *,
        type: str | None = None,
        status: str | None = "radar",
        query: str | None = None,
        min_score: int = 0,
        closing_soon: bool = False,
        timeframe: str | None = None,
        verdict: str | None = None,
        mode: str | None = None,
        source: str | None = None,
        hide_unverified: bool = False,
        profile: UserProfile | None = None,
        show_hidden: bool = False,
    ) -> _Filters:
        return cls(
            types=_csv(type),
            status=status or "radar",
            terms=(query or "").lower().split(),
            min_score=min_score,
            closing_soon=closing_soon,
            horizon=_TIMEFRAME_DAYS.get(timeframe or ""),
            verdicts=_csv(verdict),
            modes=_csv(mode),
            sources=_csv(source),
            hide_unverified=hide_unverified,
            today=date.today(),
            profile=profile,
            show_hidden=show_hidden,
        )

    def matches(self, opp: Any, user_status: str) -> bool:
        if opp.is_scam:
            return False
        if not self._status_ok(opp, user_status):
            return False
        # The radar shows what fits your profile; the pipeline shows whatever you saved.
        if self.status == "radar" and not self.show_hidden and not fits_profile(opp, self.profile):
            return False
        if self.types and opp.type.lower() not in self.types:
            return False
        if opp.fit_score < self.min_score:
            return False
        days = (opp.deadline - self.today).days if opp.deadline else None
        if self.closing_soon and (days is None or not 0 <= days <= 7):
            return False
        if self.horizon is not None and (days is None or not 0 <= days <= self.horizon):
            return False
        if self.verdicts and opp.eligibility_verdict.lower() not in self.verdicts:
            return False
        if self.modes and _mode_key(opp.mode) not in self.modes:
            return False
        if self.sources and _source_key(opp.source_name).lower() not in self.sources:
            return False
        if self.hide_unverified and not opp.extraction_ok:
            return False
        if self.terms:
            # Every term must appear somewhere ("google code" matches "Google Summer of Code").
            haystack = " ".join(
                f or ""
                for f in (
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
            if not all(t in haystack for t in self.terms):
                return False
        return True

    def _status_ok(self, opp: Any, user_status: str) -> bool:
        s = self.status
        if s == "all":
            return True
        if s == "radar":
            # Listings you can still act on; closed saved items live in the pipeline.
            return opp.status == "active" and user_status != "ignored"
        if s == "pipeline":
            return user_status in PIPELINE_STATUSES
        if s in ("in_progress", "drafting"):
            return user_status in ("in_progress", "drafting")
        return user_status == s


async def _load_listings() -> tuple[list[Any], dict[str, str]]:
    async with get_session() as session:
        opps = await get_opportunities(session, limit=None, include_inactive=True)
        states = (await session.execute(select(UserStateRow))).scalars().all()
    return opps, {row.opportunity_id: row.status for row in states}


def _sort_listings(opps: list[Any], sort: str) -> None:
    if sort == "deadline":  # soonest first; listings without a deadline last
        opps.sort(key=lambda o: (o.deadline is None, o.deadline or date.max, -o.fit_score))
    elif sort == "newest":
        opps.sort(key=lambda o: o.first_seen or datetime.min, reverse=True)
    else:
        opps.sort(key=lambda o: o.fit_score, reverse=True)


def _current_profile() -> UserProfile | None:
    """The profile as saved now (re-read per request so edits apply without a restart)."""
    try:
        return load_profile(get_settings().profile_path)
    except Exception as exc:  # a half-edited profile.yaml must not break the dashboard
        log.warning("web.profile_unreadable", error=str(exc))
        return None


def _listing_json(
    opp: Any, user_status: str, today: date, profile: UserProfile | None = None
) -> dict[str, Any]:
    return {
        "hidden_reason": hidden_reason(opp, profile),
        "id": opp.external_id,
        "title": opp.title,
        "type": opp.type,
        "organizer": opp.organizer or "",
        "deadline": opp.deadline.isoformat() if opp.deadline else None,
        "days_left": (opp.deadline - today).days if opp.deadline else None,
        "mode": _mode_key(opp.mode),
        "location": opp.location or "",
        "cost": opp.cost,
        "reward": opp.reward,
        "eligibility_verdict": opp.eligibility_verdict,
        "eligibility_reason": opp.eligibility_reason,
        "fit_score": opp.fit_score,
        "fit_reason": opp.fit_reason,
        "application_url": opp.application_url or opp.source_url,
        "source_name": _source_key(opp.source_name),
        "status": user_status,
        "listing_status": opp.status,
        "details_extracted": opp.extraction_ok,
        "first_seen": _iso(opp.first_seen),
        "last_seen": _iso(opp.last_seen),
    }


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
