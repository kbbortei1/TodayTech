"""CV reading, caching, use in scoring, and the web endpoints that manage it."""

from __future__ import annotations

import pytest
from docx import Document

from todaytech.apply import cv as cvmod
from todaytech.apply.cv import (
    CVProfile,
    cv_keywords,
    cv_summary_for_prompt,
    load_cv_profile,
    read_cv_text,
    set_profile_cv_path,
    with_cv_skills,
)
from todaytech.core.models import UserProfile

PARSED = {
    "headline": "CS student building ML tools",
    "education": [{"institution": "KNUST", "degree": "BSc", "field": "CS", "dates": "2023-2027"}],
    "experience": [
        {
            "role": "Intern",
            "organization": "Acme",
            "dates": "2025",
            "highlights": ["Cut API latency 40%", None],
        }
    ],
    "projects": [
        {
            "name": "CropCam",
            "description": "Plant disease detector",
            "technologies": ["PyTorch", "FastAPI"],
        }
    ],
    "skills": ["Python", "Docker"],
    "achievements": ["Won HackGhana 2025"],
    "links": None,
}


class FakeLLM:
    def __init__(self):
        self.calls = 0

    async def generate_json(self, prompt, *, system=""):
        self.calls += 1
        assert "Cut API latency" in prompt or "CV TEXT" in prompt
        return dict(PARSED)


@pytest.fixture
def workdir(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(cvmod, "CV_DIR", tmp_path / "data/cv")
    monkeypatch.setattr(cvmod, "CACHE_PATH", tmp_path / "data/cv_profile.json")
    return tmp_path


def test_reads_docx_and_markdown(workdir):
    doc = Document()
    doc.add_paragraph("Intern at Acme — Cut API latency 40%")
    table = doc.add_table(rows=1, cols=2)
    table.rows[0].cells[0].text = "Python"
    table.rows[0].cells[1].text = "Docker"
    doc.save(str(workdir / "cv.docx"))
    text = read_cv_text(workdir / "cv.docx")
    assert "Cut API latency 40%" in text and "Python | Docker" in text

    (workdir / "cv.md").write_text("# Me\n\n\n\n\nSkills: Python", encoding="utf-8")
    assert read_cv_text(workdir / "cv.md") == "# Me\n\nSkills: Python"

    with pytest.raises(ValueError):
        read_cv_text(workdir / "cv.exe")


async def test_extracts_once_and_caches_until_the_file_changes(workdir):
    cv_file = workdir / "cv.md"
    cv_file.write_text("Intern at Acme. Cut API latency 40%.", encoding="utf-8")
    profile = UserProfile(cv_path=str(cv_file))
    llm = FakeLLM()

    first = await load_cv_profile(profile, llm)
    second = await load_cv_profile(profile, llm)
    assert first == second and llm.calls == 1  # cached
    assert first.experience[0].highlights == ["Cut API latency 40%"]  # nulls dropped
    assert first.links == []

    cv_file.write_text("Intern at Acme. Cut API latency 40%. Now also Rust.", encoding="utf-8")
    await load_cv_profile(profile, llm)
    assert llm.calls == 2  # file changed → re-read


async def test_no_cv_means_none():
    assert await load_cv_profile(UserProfile(), FakeLLM()) is None
    assert await load_cv_profile(UserProfile(cv_path="nope/missing.pdf"), FakeLLM()) is None


def test_cv_feeds_scoring_and_prompts():
    parsed = CVProfile.model_validate(cvmod._clean(PARSED))
    assert cv_keywords(parsed) == ["Python", "Docker", "PyTorch", "FastAPI"]
    merged = with_cv_skills(UserProfile(skills=["python", "SQL"]), parsed)
    assert merged.skills == [
        "python",
        "SQL",
        "Docker",
        "PyTorch",
        "FastAPI",
    ]  # case-insensitive dedupe
    summary = cv_summary_for_prompt(parsed)
    assert "Intern, Acme, 2025" in summary and "CropCam [PyTorch, FastAPI]" in summary
    assert with_cv_skills(UserProfile(skills=["x"]), None).skills == ["x"]


def test_set_profile_cv_path_keeps_comments(tmp_path):
    profile = tmp_path / "profile.yaml"
    profile.write_text('name: "Me"  # my name\ncv_path: ""\n# trailing comment\n', encoding="utf-8")
    set_profile_cv_path(profile, "C:\\Users\\me\\cv.pdf")
    text = profile.read_text(encoding="utf-8")
    assert "# my name" in text and "# trailing comment" in text
    assert 'cv_path: "C:\\Users\\me\\cv.pdf"' in text

    bare = tmp_path / "bare.yaml"
    bare.write_text("name: Me", encoding="utf-8")
    set_profile_cv_path(bare, "data/cv/cv.pdf")
    assert bare.read_text(encoding="utf-8") == 'name: Me\ncv_path: "data/cv/cv.pdf"\n'
