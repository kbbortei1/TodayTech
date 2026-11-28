"""Digest selection and Telegram delivery."""

from datetime import date, datetime, timedelta
from types import SimpleNamespace

import httpx

from todaytech.core.digest import format_digest
from todaytech.core.notify import send_chunks, send_telegram, split_message


def _opp(i: int, *, score: int, days: int | None, verdict: str = "Eligible"):
    today = date.today()
    return SimpleNamespace(
        external_id=f"id{i:04d}xxxxxxxx",
        title=f"Listing {i}",
        type="hackathon",
        organizer="Org",
        deadline=today + timedelta(days=days) if days is not None else None,
        fit_score=score,
        fit_reason="",
        eligibility_verdict=verdict,
        is_scam=False,
        status="active",
        application_url=f"https://example.org/{i}",
        source_url="",
        first_seen=datetime.now() - timedelta(days=5),
    )


def test_closing_soon_is_not_limited_to_top_scorers():
    # 60 high scorers with no deadline would previously crowd out every closing listing.
    opps = [_opp(i, score=90, days=None) for i in range(60)]
    opps += [_opp(1000 + i, score=20, days=i % 7) for i in range(12)]
    text = format_digest(opps)
    closing = text.split("CLOSING SOON")[1].split("WORTH PLANNING")[0]
    assert closing.count("**Listing 10") == 10  # capped at 10, soonest first
    assert "2 more on the dashboard" in closing
    assert "(12 closing within 7 days)" in text


def test_ineligible_and_past_listings_are_left_out():
    text = format_digest(
        [_opp(1, score=90, days=3, verdict="Not eligible"), _opp(2, score=50, days=-1)]
    )
    assert "Listing 1" not in text and "Listing 2" not in text


def test_split_message_respects_limit_and_lines():
    text = "\n".join(f"line {i} " + "x" * 50 for i in range(200))
    chunks = split_message(text, limit=1000)
    assert all(len(c) <= 1000 for c in chunks)
    assert "\n".join(chunks).count("line ") == 200
    assert split_message("y" * 2500, limit=1000) == ["y" * 1000, "y" * 1000, "y" * 500]


async def test_send_telegram_chunks_and_falls_back_to_plain_text():
    sent: list[dict] = []

    def handler(request: httpx.Request) -> httpx.Response:
        import json

        body = json.loads(request.content)
        sent.append(body)
        if body.get("parse_mode") == "Markdown" and "under_score" in body["text"]:
            return httpx.Response(400, json={"description": "Bad Request: can't parse entities"})
        return httpx.Response(200, json={"ok": True})

    text = "**Title**\n" + "\n".join("row " + "z" * 100 for _ in range(60)) + "\nunder_score"
    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        ok, message = await send_telegram("TOKEN", 1, text, client=client)
    assert ok and "Sent 2 messages" in message
    assert sent[0]["text"].startswith("*Title*")  # legacy Markdown bold
    assert sent[-1].get("parse_mode") is None  # the unparseable chunk was resent as plain


async def test_send_telegram_reports_api_errors_without_token():
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(403, json={"description": "Forbidden: bot was blocked"})

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        ok, message = await send_telegram("SECRET-TOKEN", 1, "hi", client=client)
    assert not ok and "403" in message and "SECRET-TOKEN" not in message


async def test_send_chunks_falls_back_for_bot_library_errors():
    calls: list[str | None] = []

    async def send(chunk, parse_mode):
        calls.append(parse_mode)
        if parse_mode:
            raise RuntimeError("Can't parse entities: can't find end of the entity")

    assert await send_chunks(send, "a_b") == 1
    assert calls == ["Markdown", None]


def test_profile_leaves_out_types_you_dont_follow():
    from todaytech.core.models import UserProfile

    grant = _opp(2, score=80, days=4)
    grant.type = "grant"
    opps = [_opp(1, score=80, days=4), grant]
    profile = UserProfile(opportunity_types=["hackathon"])
    text = format_digest(opps, profile=profile)
    assert "Listing 1" in text and "Listing 2" not in text
    assert "Listing 2" in format_digest(opps)  # without a profile only eligibility filters
