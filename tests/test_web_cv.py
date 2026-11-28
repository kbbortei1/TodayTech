"""Web endpoints for the CV, and same-origin protection for the API."""

from __future__ import annotations

import pytest
from httpx import ASGITransport, AsyncClient

from todaytech.apply import cv as cvmod
from todaytech.apply.cv import CVProfile

PARSED = {"headline": "CS student", "skills": ["Python"]}


@pytest.fixture
def workdir(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(cvmod, "CV_DIR", tmp_path / "data/cv")
    monkeypatch.setattr(cvmod, "CACHE_PATH", tmp_path / "data/cv_profile.json")
    return tmp_path


@pytest.fixture
async def client(workdir, monkeypatch):
    from todaytech.core import config
    from todaytech.core.database import init_db
    from todaytech.web.app import create_app

    (workdir / "profile.yaml").write_text("name: Me\ncountry: Ghana\n", encoding="utf-8")
    config.get_settings.cache_clear()
    monkeypatch.setenv("GEMINI_API_KEY", "")
    await init_db(f"sqlite+aiosqlite:///{(workdir / 'test.db').as_posix()}")

    async def fake_load(profile, llm, *, refresh=False):
        return CVProfile.model_validate(PARSED)

    monkeypatch.setattr(cvmod, "load_cv_profile", fake_load)
    transport = ASGITransport(app=create_app())
    async with AsyncClient(transport=transport, base_url="http://test") as c:
        yield c
    config.get_settings.cache_clear()


async def test_upload_view_and_remove_cv(client, workdir):
    assert (await client.get("/api/cv")).json() == {"configured": False}

    res = await client.post(
        "/api/cv",
        params={"filename": "My CV.md"},
        content=b"Intern at Acme",
        headers={"content-type": "application/octet-stream"},
    )
    assert res.status_code == 200 and res.json()["parsed"]
    assert (workdir / "data/cv/cv.md").read_bytes() == b"Intern at Acme"
    assert 'data/cv/cv.md"' in (workdir / "profile.yaml").read_text(encoding="utf-8")

    assert (await client.get("/api/cv")).json()["configured"] is True

    bad = await client.post("/api/cv", params={"filename": "cv.exe"}, content=b"x")
    assert bad.status_code == 400

    assert (await client.delete("/api/cv")).json() == {"success": True}
    assert not list((workdir / "data/cv").glob("cv.*"))


async def test_cross_site_writes_are_refused(client):
    evil = {"origin": "https://evil.example", "content-type": "application/octet-stream"}
    res = await client.post("/api/cv", params={"filename": "cv.md"}, content=b"x", headers=evil)
    assert res.status_code == 403
    same = {"origin": "http://test"}
    assert (await client.post("/api/profile", json={"name": "Me"}, headers=same)).status_code == 200
    # Reads carry no CORS allowance, so other sites can't read the API either.
    res = await client.get("/api/cv", headers={"origin": "https://evil.example"})
    assert "access-control-allow-origin" not in res.headers


async def test_profile_save_only_accepts_known_fields(client, workdir):
    res = await client.post("/api/profile", json={"name": "New", "cv_path": "/etc/passwd"})
    assert res.status_code == 200
    text = (workdir / "profile.yaml").read_text(encoding="utf-8")
    assert "New" in text and "/etc/passwd" not in text
