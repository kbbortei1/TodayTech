"""CV support: read the user's CV, turn it into structured facts once, and reuse them.

The CV file and its parsed form stay on this machine (``data/`` is gitignored).  The
CV text is sent to the configured LLM once per file version to extract facts; the
result is cached in ``data/cv_profile.json`` and reused for scoring and drafting
until the file changes.

The extraction is told to copy facts only — drafts built on it must never claim
experience the CV doesn't contain.
"""

from __future__ import annotations

import hashlib
import json
import re
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import structlog
from pydantic import BaseModel, Field

log = structlog.get_logger()

SUPPORTED_SUFFIXES = (".pdf", ".docx", ".md", ".txt")
CV_DIR = Path("data/cv")
CACHE_PATH = Path("data/cv_profile.json")
_TEXT_LIMIT = 30_000


# ---------------------------------------------------------------------------
# Structured CV
# ---------------------------------------------------------------------------


class Education(BaseModel):
    institution: str = ""
    degree: str = ""
    field: str = ""
    dates: str = ""


class Experience(BaseModel):
    role: str = ""
    organization: str = ""
    dates: str = ""
    highlights: list[str] = Field(default_factory=list)


class Project(BaseModel):
    name: str = ""
    description: str = ""
    technologies: list[str] = Field(default_factory=list)
    link: str = ""


class CVProfile(BaseModel):
    headline: str = ""
    education: list[Education] = Field(default_factory=list)
    experience: list[Experience] = Field(default_factory=list)
    projects: list[Project] = Field(default_factory=list)
    skills: list[str] = Field(default_factory=list)
    achievements: list[str] = Field(default_factory=list)
    links: list[str] = Field(default_factory=list)


# ---------------------------------------------------------------------------
# Reading files
# ---------------------------------------------------------------------------


def read_cv_text(path: Path) -> str:
    """Plain text of a PDF, DOCX, Markdown or text CV."""
    suffix = path.suffix.lower()
    if suffix not in SUPPORTED_SUFFIXES:
        raise ValueError(f"Unsupported CV format {suffix!r}; use {', '.join(SUPPORTED_SUFFIXES)}")
    if suffix == ".pdf":
        from pypdf import PdfReader

        reader = PdfReader(str(path))
        text = "\n".join(page.extract_text() or "" for page in reader.pages)
    elif suffix == ".docx":
        from docx import Document

        doc = Document(str(path))
        parts = [p.text for p in doc.paragraphs]
        for table in doc.tables:
            for row in table.rows:
                parts.append(" | ".join(cell.text for cell in row.cells))
        text = "\n".join(parts)
    else:
        text = path.read_text(encoding="utf-8", errors="replace")
    text = re.sub(r"[ \t]+", " ", text)
    text = re.sub(r"\n{3,}", "\n\n", text).strip()
    if not text:
        raise ValueError(
            "No text could be read from the CV. If it is a scanned PDF, export a text PDF "
            "or a DOCX instead."
        )
    return text[:_TEXT_LIMIT]


def file_digest(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


# ---------------------------------------------------------------------------
# Extraction (cached per file version)
# ---------------------------------------------------------------------------

_CV_PROMPT = """Extract the facts in this CV into JSON.

CV TEXT:
{cv_text}

Return JSON with exactly these keys:
{{
  "headline": "one line: who this person is, from the CV",
  "education": [{{"institution": "", "degree": "", "field": "", "dates": ""}}],
  "experience": [{{"role": "", "organization": "", "dates": "", "highlights": ["concrete things they did or achieved"]}}],
  "projects": [{{"name": "", "description": "", "technologies": [""], "link": ""}}],
  "skills": ["technical and professional skills named in the CV"],
  "achievements": ["awards, competitions, publications, leadership roles"],
  "links": ["GitHub, portfolio, LinkedIn URLs found in the CV"]
}}

RULES:
- Copy facts only. Never add skills, roles, dates, numbers or results the CV does not state.
- Keep each highlight short and specific, with any numbers the CV gives.
- Use empty strings or empty lists for anything not present.
"""


def _cv_path(profile: Any) -> Path | None:
    raw = str(getattr(profile, "cv_path", "") or "").strip()
    if not raw:
        return None
    path = Path(raw).expanduser()
    return path if path.is_file() else None


def read_cache() -> dict[str, Any] | None:
    if not CACHE_PATH.exists():
        return None
    try:
        data = json.loads(CACHE_PATH.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else None
    except ValueError:
        return None


async def load_cv_profile(profile: Any, llm: Any, *, refresh: bool = False) -> CVProfile | None:
    """The parsed CV for ``profile.cv_path``; extracted with the LLM only when the file changed.

    Returns None when no CV is configured, the file is missing, or extraction fails
    (callers then work from profile.yaml alone).
    """
    path = _cv_path(profile)
    if path is None:
        return None
    digest = file_digest(path)
    cache = read_cache()
    if not refresh and cache and cache.get("sha256") == digest:
        try:
            return CVProfile.model_validate(cache.get("profile", {}))
        except ValueError:
            pass  # cache from an older format: re-extract

    try:
        text = read_cv_text(path)
        data = await llm.generate_json(
            _CV_PROMPT.format(cv_text=text),
            system="You extract facts from CVs. You never invent anything.",
        )
        cv = CVProfile.model_validate(_clean(data))
    except Exception as exc:
        log.warning("cv.extract_failed", path=str(path), error=str(exc)[:300])
        return None

    CACHE_PATH.parent.mkdir(parents=True, exist_ok=True)
    CACHE_PATH.write_text(
        json.dumps(
            {
                "sha256": digest,
                "source": str(path),
                "parsed_at": datetime.now(UTC).isoformat(),
                "profile": cv.model_dump(),
            },
            indent=2,
        ),
        encoding="utf-8",
    )
    log.info("cv.extracted", experience=len(cv.experience), projects=len(cv.projects))
    return cv


def cached_cv_profile(profile: Any) -> CVProfile | None:
    """The cached parse if it matches the current file — never calls the LLM."""
    path = _cv_path(profile)
    cache = read_cache()
    if path is None or not cache or cache.get("sha256") != file_digest(path):
        return None
    try:
        return CVProfile.model_validate(cache.get("profile", {}))
    except ValueError:
        return None


def _clean(data: Any) -> Any:
    """Drop nulls so pydantic defaults apply (models answer null for missing fields)."""
    if isinstance(data, dict):
        return {k: _clean(v) for k, v in data.items() if v is not None}
    if isinstance(data, list):
        return [_clean(v) for v in data if v is not None]
    return data


# ---------------------------------------------------------------------------
# Using the CV
# ---------------------------------------------------------------------------


def cv_keywords(cv: CVProfile | None) -> list[str]:
    """Skills and technologies from the CV, for relevance matching."""
    if cv is None:
        return []
    words = list(cv.skills)
    for project in cv.projects:
        words.extend(project.technologies)
    seen: set[str] = set()
    result = []
    for word in words:
        key = word.strip().lower()
        if key and key not in seen and len(key) > 1:
            seen.add(key)
            result.append(word.strip())
    return result


def with_cv_skills(profile: Any, cv: CVProfile | None, *, limit: int = 30) -> Any:
    """A copy of the profile whose skills also include the CV's (for scoring only)."""
    extra = cv_keywords(cv)
    if not extra:
        return profile
    merged: list[str] = []
    seen: set[str] = set()
    for skill in [*profile.skills, *extra]:
        if skill.lower() not in seen:
            seen.add(skill.lower())
            merged.append(skill)
    return profile.model_copy(update={"skills": merged[:limit]})


def cv_summary_for_prompt(cv: CVProfile | None, limit: int = 3000) -> str:
    """A compact, fact-only rendering of the CV for LLM prompts."""
    if cv is None:
        return ""
    lines: list[str] = []
    if cv.headline:
        lines.append(cv.headline)
    for ed in cv.education:
        lines.append(
            f"Education: {', '.join(p for p in (ed.degree, ed.field, ed.institution, ed.dates) if p)}"
        )
    for ex in cv.experience:
        head = ", ".join(p for p in (ex.role, ex.organization, ex.dates) if p)
        lines.append(f"Experience: {head}")
        lines.extend(f"  - {h}" for h in ex.highlights[:4])
    for pr in cv.projects:
        tech = f" [{', '.join(pr.technologies)}]" if pr.technologies else ""
        lines.append(f"Project: {pr.name}{tech} — {pr.description}")
    if cv.skills:
        lines.append(f"Skills: {', '.join(cv.skills)}")
    lines.extend(f"Achievement: {a}" for a in cv.achievements)
    return "\n".join(lines)[:limit]


def store_uploaded_cv(filename: str, content: bytes) -> Path:
    """Save an uploaded CV as data/cv/cv.<ext>, replacing any previous one."""
    suffix = Path(filename).suffix.lower()
    if suffix not in SUPPORTED_SUFFIXES:
        raise ValueError(f"Unsupported CV format {suffix!r}; use {', '.join(SUPPORTED_SUFFIXES)}")
    CV_DIR.mkdir(parents=True, exist_ok=True)
    for old in CV_DIR.glob("cv.*"):
        old.unlink()
    target = CV_DIR / f"cv{suffix}"
    target.write_bytes(content)
    return target


def remove_cv() -> None:
    for old in CV_DIR.glob("cv.*"):
        old.unlink()
    CACHE_PATH.unlink(missing_ok=True)


def set_profile_cv_path(profile_file: Path, cv_path: str) -> None:
    """Set ``cv_path`` in profile.yaml with a line edit, keeping the user's comments."""
    line = f'cv_path: "{cv_path}"' if cv_path else 'cv_path: ""'
    text = profile_file.read_text(encoding="utf-8") if profile_file.exists() else ""
    pattern = re.compile(r"^cv_path:.*$", re.M)
    if pattern.search(text):
        # A callable, so backslashes in a Windows path aren't read as regex escapes.
        text = pattern.sub(lambda _match: line, text, count=1)
    else:
        text = text.rstrip("\n") + ("\n" if text else "") + line + "\n"
    profile_file.write_text(text, encoding="utf-8")
