"""Application assistant — helps users prepare materials for an opportunity.

Steps:
1. Read the listing — including its own page — and list the exact requirements.
2. Build a checklist of what the user has vs still needs.
3. Compare the user's CV with the listing: strengths with evidence, gaps, and
   specific CV tweaks for this application.
4. Draft tailored materials from facts in the CV and profile only.
5. For hackathons: idea shortlist + 48-hour build plan.
6. Save everything as Markdown (+ DOCX for drafts) in data/drafts/<id>/, with a
   ``pack.json`` manifest the web dashboard reads.

NEVER submits anything on the user's behalf.
"""

from __future__ import annotations

import json
import re
from dataclasses import asdict, dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import structlog
from docx import Document
from sqlalchemy import select

from todaytech.apply.cv import cv_summary_for_prompt, load_cv_profile
from todaytech.collectors.pages import fetch_page_text, page_client
from todaytech.core.config import Settings, load_profile
from todaytech.core.database import ApplicationRow, OpportunityRow, get_session
from todaytech.core.llm import create_llm_client_from_settings

log = structlog.get_logger()

DRAFTS_ROOT = Path("data/drafts")
_LISTING_LIMIT = 6000


# ---------------------------------------------------------------------------
# Prompts
# ---------------------------------------------------------------------------

_REQUIREMENTS_PROMPT = """Analyze this opportunity and list all application requirements.

OPPORTUNITY:
- Title: {title}
- Type: {type}
- Organizer: {organizer}
- Reward: {reward}
- Source URL: {source_url}

LISTING TEXT (from the listing and its page):
{listing_text}

Return JSON:
{{
  "requirements": ["each stated requirement or eligibility rule"],
  "documents_needed": ["CV", "motivation letter", "transcript", ...],
  "has_essay": true/false,
  "essay_prompts": ["exact essay or short-answer questions, if stated"],
  "needs_referees": true/false,
  "referee_count": 0,
  "additional_links_needed": ["portfolio", "github", ...],
  "notes": "anything else an applicant must know (dates, format, word limits)"
}}
Only list what the listing actually says. If the text is thin, say so in "notes".
"""

_FIT_PROMPT = """Compare this candidate with the opportunity.

OPPORTUNITY: {title} ({type}) by {organizer}
REQUIREMENTS:
{requirements}

LISTING TEXT:
{listing_text}

CANDIDATE (facts from their CV and profile):
{candidate}

Return JSON:
{{
  "strengths": [{{"point": "why they fit", "evidence": "the exact CV/profile fact"}}],
  "gaps": ["requirement or preference the candidate shows no evidence for"],
  "cv_tweaks": ["specific edits to the CV for THIS application: which existing bullet to move up, reword, or quantify, and which keywords from the listing to use"],
  "keywords": ["terms from the listing worth mirroring"]
}}
Never suggest claiming experience the candidate doesn't have; for missing items, suggest how to address the gap honestly.
"""

_DRAFT_PROMPT = """Write a {draft_type} for this application.

OPPORTUNITY:
- Title: {title}
- Type: {type}
- Organizer: {organizer}
- Reward: {reward}
{essay_prompts}
WHAT THE LISTING SAYS:
{listing_text}

CANDIDATE:
- Name: {name}
- Field: {field_of_study}, {level}, year {year}
- University: {university}
- Skills: {skills}
- Interests: {interests}
- Causes: {causes}

FROM THEIR CV:
{cv}

{voice_instruction}

RULES:
- Use only facts listed above. Never invent experience, numbers, awards or dates.
- Where a fact is needed but unknown, write a [bracketed placeholder] for the candidate to fill.
- Tie the candidate's real experience to what this listing asks for. Be specific; no filler.
- Keep it under {word_limit} words unless the listing states another limit.
"""

_HACKATHON_PROMPT = """Generate hackathon preparation materials for this event.

HACKATHON:
- Title: {title}
- What the listing says: {listing_text}
- Prizes: {reward}

PARTICIPANT:
- Skills: {skills}
- Interests: {interests}
- Level: {level}
- From their CV: {cv}

Return JSON:
{{
  "ideas": [
    {{
      "name": "Project Name",
      "description": "One paragraph",
      "tech_stack": ["list"],
      "matches_theme": true/false,
      "difficulty": "beginner|intermediate|advanced",
      "unique_angle": "what makes this stand out"
    }}
  ],
  "build_plan_48h": {{
    "hours 0-4": "Setup and planning",
    "hours 4-12": "Core features",
    "hours 12-24": "MVP completion",
    "hours 24-36": "Polish and testing",
    "hours 36-44": "Documentation and demo prep",
    "hours 44-48": "Final testing and submission"
  }},
  "tips": ["list of hackathon tips"]
}}
"""


# ---------------------------------------------------------------------------
# Result
# ---------------------------------------------------------------------------


@dataclass
class DraftFile:
    name: str  # file stem, e.g. "motivation_letter"
    title: str
    kind: str  # draft | analysis | prep
    has_docx: bool = False


@dataclass
class ApplicationPack:
    opportunity_id: str
    title: str
    drafts_dir: str
    used_cv: bool
    used_page: bool
    generated_at: str
    files: list[DraftFile] = field(default_factory=list)
    summary: str = ""


def drafts_dir_for(external_id: str) -> Path:
    return DRAFTS_ROOT / external_id[:16]


def read_pack(external_id: str) -> dict[str, Any] | None:
    """The saved pack manifest plus each file's Markdown, for the dashboard."""
    folder = drafts_dir_for(external_id)
    manifest = folder / "pack.json"
    if not manifest.exists():
        return None
    try:
        pack = json.loads(manifest.read_text(encoding="utf-8"))
    except ValueError:
        return None
    for item in pack.get("files", []):
        md = folder / f"{item['name']}.md"
        item["content"] = md.read_text(encoding="utf-8") if md.exists() else ""
    return pack


# ---------------------------------------------------------------------------
# Main assistant
# ---------------------------------------------------------------------------


async def run_application_assistant(opp_id: str, settings: Settings) -> str:
    """Prepare an application pack and return a readable summary (bot/CLI/web)."""
    pack = await prepare_application(opp_id, settings)
    return pack.summary if isinstance(pack, ApplicationPack) else pack


async def prepare_application(opp_id: str, settings: Settings) -> ApplicationPack | str:
    """Run the full assistant. Returns the pack, or an error message string."""
    profile = load_profile(settings.profile_path)
    if profile is None:
        return "❌ Profile not found. Run `todaytech init` first."

    opp = await _find_opportunity(opp_id)
    if opp is None:
        return f"❌ Opportunity `{opp_id}` not found."

    llm = create_llm_client_from_settings(settings)
    cv = await load_cv_profile(profile, llm)
    cv_text = cv_summary_for_prompt(cv) or "(no CV provided)"
    listing_text, used_page = await _listing_text(opp)

    folder = drafts_dir_for(opp.external_id)
    folder.mkdir(parents=True, exist_ok=True)
    files: list[DraftFile] = []
    lines: list[str] = [f"📝 **Application Assistant: {opp.title}**\n"]
    if not used_page and len(listing_text) < 200:
        lines.append(
            "⚠️ Little detail was available for this listing; check the page and fill "
            "the [placeholders] in the drafts.\n"
        )

    # 1. Requirements
    lines.append("**Step 1: Requirements**\n")
    try:
        reqs = await llm.generate_json(
            _REQUIREMENTS_PROMPT.format(
                title=opp.title,
                type=opp.type,
                organizer=opp.organizer or "Not stated",
                reward=opp.reward or "Not stated",
                source_url=opp.source_url or opp.application_url,
                listing_text=listing_text or "Not available",
            ),
            system="You are an application requirements analyst.",
        )
    except Exception as exc:
        reqs = {}
        lines.append(f"  ⚠️ Could not analyse requirements: {exc}\n")
    for req in reqs.get("requirements", []) or []:
        lines.append(f"  • {req}")
    lines.append("")

    # 2. Checklist
    lines.append("**Step 2: Checklist**\n")
    have, need = _checklist(reqs.get("documents_needed", []) or [], has_cv=cv is not None)
    if have:
        lines.append("✅ **You have:** " + ", ".join(have))
    if need:
        lines.append("📝 **You need:** " + ", ".join(need))
    lines.append("")

    # 3. Fit and CV tweaks
    candidate = _candidate_text(profile, cv_text)
    try:
        fit = await llm.generate_json(
            _FIT_PROMPT.format(
                title=opp.title,
                type=opp.type,
                organizer=opp.organizer or "the organiser",
                requirements="\n".join(f"- {r}" for r in reqs.get("requirements", []) or [])
                or "Not stated",
                listing_text=listing_text[:3000] or "Not available",
                candidate=candidate,
            ),
            system="You are a candid application coach.",
        )
        _write(folder, "fit_and_cv_tips", _fit_markdown(fit, has_cv=cv is not None))
        files.append(DraftFile("fit_and_cv_tips", "Fit & CV tips", "analysis"))
        lines.append(
            f"**Step 3: Fit** — {len(fit.get('strengths', []) or [])} strengths, "
            f"{len(fit.get('gaps', []) or [])} gaps, "
            f"{len(fit.get('cv_tweaks', []) or [])} CV tweaks\n"
        )
    except Exception as exc:
        lines.append(f"⚠️ Fit analysis failed: {exc}\n")

    # 4. Drafts
    lines.append("**Step 4: Drafts**\n")
    essay_prompts = [p for p in reqs.get("essay_prompts", []) or [] if isinstance(p, str)]
    for draft_type, word_limit in _draft_types(opp.type, essay_prompts):
        name = re.sub(r"[^a-z0-9]+", "_", draft_type.lower()).strip("_")
        try:
            draft = await llm.generate(
                _DRAFT_PROMPT.format(
                    draft_type=draft_type,
                    title=opp.title,
                    type=opp.type,
                    organizer=opp.organizer or "the organiser",
                    reward=opp.reward or "Not stated",
                    essay_prompts=(
                        "- Questions to answer:\n"
                        + "\n".join(f"  * {p}" for p in essay_prompts)
                        + "\n"
                        if draft_type == "essay answers"
                        else ""
                    ),
                    listing_text=listing_text[:2500] or "Not available",
                    name=profile.name or "[your name]",
                    field_of_study=profile.field_of_study,
                    level=profile.level,
                    year=profile.year,
                    university=profile.university or "[your university]",
                    skills=", ".join(profile.skills[:10]),
                    interests=", ".join(profile.interests[:5]),
                    causes=", ".join(profile.causes[:3]),
                    cv=cv_text,
                    voice_instruction=_voice_instruction(profile),
                    word_limit=word_limit,
                ),
                system="You are a professional application writer. You never invent facts.",
            )
            _write(folder, name, f"# {draft_type.title()}\n\n{draft.strip()}\n")
            _write_docx(folder, name, draft_type.title(), draft)
            files.append(DraftFile(name, draft_type.title(), "draft", has_docx=True))
            lines.append(f"✅ {draft_type.title()} → `{folder / name}.md` + `.docx`")
        except Exception as exc:
            lines.append(f"⚠️ {draft_type.title()} draft failed: {exc}")
    lines.append("")

    # 5. Hackathon prep
    if opp.type in ("hackathon", "competition"):
        try:
            hack = await llm.generate_json(
                _HACKATHON_PROMPT.format(
                    title=opp.title,
                    listing_text=listing_text[:1500] or "Not available",
                    reward=opp.reward or "Not stated",
                    skills=", ".join(profile.skills[:10]),
                    interests=", ".join(profile.interests[:5]),
                    level=profile.level,
                    cv=cv_text[:1200],
                ),
                system="You are a hackathon strategy advisor.",
            )
            _write(folder, "hackathon_prep", _hackathon_markdown(hack))
            files.append(DraftFile("hackathon_prep", "Hackathon prep", "prep"))
            lines.append(f"💡 Hackathon prep: {len(hack.get('ideas', []) or [])} project ideas\n")
        except Exception as exc:
            lines.append(f"⚠️ Hackathon prep failed: {exc}\n")

    pack = ApplicationPack(
        opportunity_id=opp.external_id,
        title=opp.title,
        drafts_dir=str(folder),
        used_cv=cv is not None,
        used_page=used_page,
        generated_at=datetime.now(UTC).isoformat(),
        files=files,
    )
    (folder / "pack.json").write_text(json.dumps(asdict(pack), indent=2), encoding="utf-8")
    await _record_application(opp.external_id, reqs, str(folder))

    lines.append("**Next steps:**")
    lines.append(f"  📁 Saved to `{folder}`")
    lines.append("  ✏️ Fill the [placeholders] and make the drafts sound like you")
    if not cv:
        lines.append("  📄 Add your CV (Preferences → CV) for drafts built on your real experience")
    if opp.application_url:
        lines.append(f"  🔗 Apply here: {opp.application_url}")
    lines.append("  ⚠️ Nothing is submitted for you — you're in control.")
    pack.summary = "\n".join(lines)
    return pack


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


async def _find_opportunity(opp_id: str) -> OpportunityRow | None:
    async with get_session() as session:
        exact = await session.execute(
            select(OpportunityRow).where(OpportunityRow.external_id == opp_id)
        )
        row = exact.scalar_one_or_none()
        if row is not None:
            return row
        prefixed = await session.execute(
            select(OpportunityRow).where(OpportunityRow.external_id.startswith(opp_id)).limit(2)
        )
        matches = list(prefixed.scalars())
        return matches[0] if len(matches) == 1 else None  # ambiguous prefix: no guess


async def _listing_text(opp: OpportunityRow) -> tuple[str, bool]:
    """Everything known about the listing, plus its live page when reachable."""
    parts = [opp.eligibility_text or "", opp.raw_text or ""]
    url = opp.application_url or opp.source_url
    page = ""
    if url:
        async with page_client() as client:
            page = await fetch_page_text(client, url)
    if page:
        parts.append(page)
    text = "\n\n".join(p.strip() for p in parts if p and p.strip())
    return text[:_LISTING_LIMIT], bool(page)


def _checklist(documents: list[str], *, has_cv: bool) -> tuple[list[str], list[str]]:
    have, need = [], []
    for doc in documents:
        if not isinstance(doc, str):
            continue
        lowered = doc.lower()
        if ("cv" in lowered or "resume" in lowered or "résumé" in lowered) and has_cv:
            have.append(doc)
        else:
            need.append(doc)
    return have, need


def _candidate_text(profile: Any, cv_text: str) -> str:
    return (
        f"Field: {profile.field_of_study}; level: {profile.level}, year {profile.year}; "
        f"country: {profile.country or 'not stated'}\n"
        f"Skills: {', '.join(profile.skills)}\nInterests: {', '.join(profile.interests)}\n"
        f"CV:\n{cv_text}"
    )


def _draft_types(opp_type: str, essay_prompts: list[str]) -> list[tuple[str, int]]:
    if opp_type in ("hackathon", "competition"):
        types = [("hackathon pitch", 250), ("team bio", 150)]
    else:
        types = [("motivation letter", 450), ("short bio", 150)]
    if essay_prompts:
        types.append(("essay answers", 600))
    return types


def _voice_instruction(profile: Any) -> str:
    samples = []
    for sample_path in profile.writing_samples[:2]:
        try:
            samples.append(Path(sample_path).read_text(encoding="utf-8")[:800])
        except OSError:
            continue
    if not samples:
        return ""
    return "Match the writer's voice from these samples:\n" + "\n---\n".join(samples)


def _fit_markdown(fit: dict[str, Any], *, has_cv: bool) -> str:
    lines = ["# Fit & CV tips", ""]
    if not has_cv:
        lines += ["> Based on your profile only — add your CV for evidence-based tips.", ""]
    lines.append("## Where you fit")
    for s in fit.get("strengths", []) or []:
        if isinstance(s, dict):
            evidence = f" — _{s.get('evidence')}_" if s.get("evidence") else ""
            lines.append(f"- {s.get('point', '')}{evidence}")
        else:
            lines.append(f"- {s}")
    lines += ["", "## Gaps to address"]
    lines += [f"- {g}" for g in fit.get("gaps", []) or []] or ["- None found"]
    lines += ["", "## CV tweaks for this application"]
    lines += [f"- {t}" for t in fit.get("cv_tweaks", []) or []] or ["- None suggested"]
    keywords = fit.get("keywords", []) or []
    if keywords:
        lines += ["", "## Keywords to mirror", ", ".join(str(k) for k in keywords)]
    return "\n".join(lines) + "\n"


def _hackathon_markdown(hack: dict[str, Any]) -> str:
    lines = ["# Hackathon prep", "", "## Project ideas"]
    for idea in hack.get("ideas", []) or []:
        if not isinstance(idea, dict):
            continue
        lines.append(f"### {idea.get('name', 'Idea')}")
        lines.append(str(idea.get("description", "")))
        if idea.get("tech_stack"):
            lines.append(f"**Stack:** {', '.join(map(str, idea['tech_stack']))}")
        if idea.get("unique_angle"):
            lines.append(f"**Angle:** {idea['unique_angle']}")
        if idea.get("difficulty"):
            lines.append(f"**Difficulty:** {idea['difficulty']}")
        lines.append("")
    plan = hack.get("build_plan_48h") or {}
    if isinstance(plan, dict) and plan:
        lines.append("## 48-hour plan")
        lines += [f"- **{period}:** {task}" for period, task in plan.items()]
        lines.append("")
    tips = hack.get("tips") or []
    if tips:
        lines.append("## Tips")
        lines += [f"- {tip}" for tip in tips]
    return "\n".join(lines) + "\n"


def _write(folder: Path, name: str, markdown: str) -> None:
    (folder / f"{name}.md").write_text(markdown, encoding="utf-8")


def _write_docx(folder: Path, name: str, title: str, text: str) -> None:
    doc = Document()
    doc.add_heading(title, level=1)
    for para in text.strip().split("\n\n"):
        doc.add_paragraph(para.strip())
    doc.save(str(folder / f"{name}.docx"))


async def _record_application(external_id: str, reqs: dict[str, Any], drafts_dir: str) -> None:
    """One application row per opportunity: update it rather than adding duplicates."""
    async with get_session() as session:
        rows = list(
            (
                await session.execute(
                    select(ApplicationRow).where(ApplicationRow.opportunity_id == external_id)
                )
            ).scalars()
        )
        if rows:
            row = rows[0]
            for extra in rows[1:]:  # clean up duplicates older versions created
                await session.delete(extra)
            row.requirements_json = json.dumps(reqs)
            row.drafts_dir = drafts_dir
            if row.status in ("", "saved"):
                row.status = "drafting"
        else:
            session.add(
                ApplicationRow(
                    opportunity_id=external_id,
                    status="drafting",
                    requirements_json=json.dumps(reqs),
                    drafts_dir=drafts_dir,
                )
            )
        await session.commit()
