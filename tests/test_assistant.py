"""The application assistant end to end, with a fake LLM and no network."""

from __future__ import annotations

from types import SimpleNamespace

import pytest
from sqlalchemy import select

from todaytech.apply import assistant
from todaytech.apply.cv import CVProfile
from todaytech.core.database import ApplicationRow, get_session, init_db, upsert_opportunity
from todaytech.core.models import UserProfile


class FakeLLM:
    def __init__(self):
        self.prompts: list[str] = []

    async def generate_json(self, prompt, *, system=""):
        self.prompts.append(prompt)
        if "list all application requirements" in prompt:
            return {
                "requirements": ["Undergraduate in CS", "Build an ML project"],
                "documents_needed": ["CV", "Transcript"],
                "essay_prompts": ["Why do you want to join?"],
            }
        if "Compare this candidate" in prompt:
            return {
                "strengths": [{"point": "Shipped ML", "evidence": "CropCam (PyTorch)"}],
                "gaps": ["No research experience"],
                "cv_tweaks": ["Move CropCam to the top and add its accuracy"],
                "keywords": ["machine learning"],
            }
        return {"ideas": [{"name": "Idea", "description": "d"}], "build_plan_48h": {"h0": "plan"}}

    async def generate(self, prompt, *, system="", json_mode=False):
        self.prompts.append(prompt)
        return "Dear committee,\n\nI built CropCam with PyTorch. [your GPA]"


@pytest.fixture
async def env(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(assistant, "DRAFTS_ROOT", tmp_path / "data/drafts")
    await init_db(f"sqlite+aiosqlite:///{(tmp_path / 'db.sqlite').as_posix()}")
    async with get_session() as session:
        await upsert_opportunity(
            session,
            {
                "external_id": "fellow123456789012",
                "title": "ML Fellowship",
                "type": "fellowship",
                "organizer": "Org",
                "application_url": "https://example.org/apply",
            },
        )
        await session.commit()

    llm = FakeLLM()
    monkeypatch.setattr(assistant, "create_llm_client_from_settings", lambda s: llm)
    monkeypatch.setattr(
        assistant, "load_profile", lambda p: UserProfile(name="Ama", skills=["Python"])
    )

    async def fake_cv(profile, llm):
        return CVProfile(projects=[{"name": "CropCam", "technologies": ["PyTorch"]}])

    async def fake_page(client, url):
        return "Applications close 15 January 2027. Open to CS undergraduates."

    monkeypatch.setattr(assistant, "load_cv_profile", fake_cv)
    monkeypatch.setattr(assistant, "fetch_page_text", fake_page)
    return SimpleNamespace(llm=llm, settings=SimpleNamespace(profile_path="profile.yaml"))


async def test_prepares_a_full_pack(env):
    pack = await assistant.prepare_application("fellow123456789012", env.settings)
    assert isinstance(pack, assistant.ApplicationPack)
    assert pack.used_cv and pack.used_page

    saved = assistant.read_pack("fellow123456789012")
    names = [f["name"] for f in saved["files"]]
    assert names == ["fit_and_cv_tips", "motivation_letter", "short_bio", "essay_answers"]
    tips = saved["files"][0]["content"]
    assert "CropCam (PyTorch)" in tips and "Move CropCam to the top" in tips
    assert saved["files"][1]["has_docx"]

    # The listing page and CV facts reached the drafting prompt.
    draft_prompt = next(p for p in env.llm.prompts if "Write a motivation letter" in p)
    assert "15 January 2027" in draft_prompt and "CropCam" in draft_prompt
    assert "Never invent" in draft_prompt
    assert "✅ **You have:** CV" in pack.summary


async def test_rerunning_keeps_one_application_row(env):
    for _ in range(2):
        await assistant.prepare_application("fellow123456789012", env.settings)
    async with get_session() as session:
        rows = (await session.execute(select(ApplicationRow))).scalars().all()
    assert len(rows) == 1


async def test_unknown_or_ambiguous_ids(env):
    assert "not found" in await assistant.run_application_assistant("nope", env.settings)


def test_read_pack_missing(tmp_path, monkeypatch):
    monkeypatch.setattr(assistant, "DRAFTS_ROOT", tmp_path)
    assert assistant.read_pack("none") is None
    (tmp_path / "bad").mkdir()
    (tmp_path / "bad" / "pack.json").write_text("{not json", encoding="utf-8")
    assert assistant.read_pack("bad") is None
