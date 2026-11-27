"""Tests for sources.yaml / source-pack loading."""

from datetime import date
from types import SimpleNamespace

from todaytech.core.models import UserProfile
from todaytech.core.sources import load_sources, render_query, source_queries

TODAY = date(2026, 11, 27)


def _write(path, body: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(body, encoding="utf-8")


def _settings(tmp_path) -> SimpleNamespace:
    return SimpleNamespace(sources_path=tmp_path / "sources.yaml", packs_dir=tmp_path / "packs")


def test_render_query_placeholders_and_stale_years():
    assert render_query("hackathon {year}", TODAY) == "hackathon 2026"
    assert render_query("cohort {next_year}", TODAY) == "cohort 2027"
    assert render_query("KNUST scholarship 2025", TODAY) == "KNUST scholarship 2026"
    assert render_query("intake 2027 open", TODAY) == "intake 2027 open"  # future years kept


def test_packs_are_loaded_only_when_enabled(tmp_path):
    settings = _settings(tmp_path)
    _write(
        settings.sources_path,
        """
sources:
  - {name: a, type: search_query, value: "tech internship {year}"}
  - {name: off, type: search_query, value: "disabled one", enabled: false}
  - {name: feed, type: rss, value: "https://example.org/feed"}
""",
    )
    _write(
        settings.packs_dir / "ghana.yaml",
        """
pack: {name: Ghana}
sources:
  - {name: g, type: search_query, value: "Ghana tech hackathon 2025"}
  - {name: dup, type: rss, value: "https://example.org/feed"}
""",
    )

    without = source_queries(settings, UserProfile(), today=TODAY)
    assert without == ["tech internship 2026"]

    with_pack = source_queries(settings, UserProfile(source_packs=["Ghana"]), today=TODAY)
    assert with_pack == ["tech internship 2026", "Ghana tech hackathon 2026"]

    feeds = load_sources(settings, UserProfile(source_packs=["ghana"]), source_type="rss")
    assert [f.value for f in feeds] == ["https://example.org/feed"]  # deduped across files


def test_missing_files_and_packs_are_harmless(tmp_path):
    settings = _settings(tmp_path)
    assert load_sources(settings, UserProfile(source_packs=["nowhere"])) == []
