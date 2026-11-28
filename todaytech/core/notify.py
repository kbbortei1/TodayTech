"""Telegram delivery helpers shared by the CLI, web dashboard, bot, and scheduler.

Telegram rejects messages over 4096 characters and refuses Markdown it can't
parse (an unmatched ``_`` or ``*`` in a listing title is enough).  Messages are
split on line boundaries, and a chunk Telegram can't parse is resent as plain
text instead of being dropped.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable

import httpx

TELEGRAM_LIMIT = 4000  # a little under Telegram's 4096 to leave room for entities


def split_message(text: str, limit: int = TELEGRAM_LIMIT) -> list[str]:
    """Split text into chunks of at most ``limit`` chars, preferring line breaks."""
    chunks: list[str] = []
    current = ""
    for line in text.splitlines(keepends=True):
        while len(line) > limit:  # a single overlong line: hard-split it
            if current:
                chunks.append(current)
                current = ""
            chunks.append(line[:limit])
            line = line[limit:]
        if len(current) + len(line) > limit:
            chunks.append(current)
            current = ""
        current += line
    if current.strip():
        chunks.append(current)
    return [c.rstrip("\n") for c in chunks if c.strip()]


def is_parse_error(status_code: int, body: str) -> bool:
    return status_code == 400 and "parse" in body.lower()


async def send_chunks(
    send: Callable[[str, str | None], Awaitable[object]],
    text: str,
) -> int:
    """Send ``text`` through ``send(chunk, parse_mode)`` in Telegram-sized pieces.

    For python-telegram-bot callers (bot replies, scheduled jobs).  A chunk whose
    Markdown Telegram rejects is resent as plain text.  Returns the chunk count.
    """
    chunks = split_message(text)
    for chunk in chunks:
        try:
            await send(chunk.replace("**", "*"), "Markdown")
        except Exception as exc:  # telegram.error.BadRequest: "Can't parse entities"
            if "parse" not in str(exc).lower():
                raise
            await send(chunk, None)
    return len(chunks)


async def send_telegram(
    token: str,
    chat_id: int | str,
    text: str,
    *,
    client: httpx.AsyncClient | None = None,
) -> tuple[bool, str]:
    """Send ``text`` to a chat via the Bot API. Returns (ok, human-readable result)."""
    url = f"https://api.telegram.org/bot{token}/sendMessage"
    chunks = split_message(text)
    own_client = client is None
    http = client or httpx.AsyncClient(timeout=15)
    try:
        for chunk in chunks:
            payload = {"chat_id": chat_id, "text": chunk, "disable_web_page_preview": True}
            # Telegram's legacy Markdown bolds with *single* asterisks.
            markdown = chunk.replace("**", "*")
            resp = await http.post(
                url, json={**payload, "text": markdown, "parse_mode": "Markdown"}
            )
            if is_parse_error(resp.status_code, resp.text):
                resp = await http.post(url, json=payload)  # plain text fallback
            if resp.status_code != 200:
                # The token is only in the URL, never in the response body.
                return False, f"Telegram API error ({resp.status_code}): {resp.text[:300]}"
    finally:
        if own_client:
            await http.aclose()
    return True, f"Sent {len(chunks)} message{'s' if len(chunks) != 1 else ''} to Telegram"
