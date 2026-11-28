"""Digest formatter — produces the user-facing digest text.

Grouped by: Closing Soon / New Today / Worth Planning For.
Each item: title, type, organizer, deadline, fit score, eligibility, link.
"""

from __future__ import annotations

from datetime import date, timedelta

from todaytech.core.database import OpportunityRow
from todaytech.core.eligibility import fits_profile
from todaytech.core.models import UserProfile

SECTION_LIMIT = 10


def format_digest(
    opportunities: list[OpportunityRow],
    *,
    unhealthy_sources: list[str] | None = None,
    scan_errors: list[str] | None = None,
    section_limit: int = SECTION_LIMIT,
    profile: UserProfile | None = None,
) -> str:
    """Format opportunities into a scannable digest message.

    Pass *all* current listings: each section picks its own best items (closing soonest
    first for "Closing soon", best fit for the others) and is capped at ``section_limit``.
    Pre-trimming the input by score used to hide most listings that were about to close.
    With ``profile``, listings you're not eligible for or of types you don't follow are left
    out (without it, only "Not eligible" ones are).
    """
    if not opportunities:
        return "📭 No new opportunities found in this scan.\n\nTry broadening your profile or adding more sources."

    today = date.today()
    closing_soon: list[OpportunityRow] = []
    new_today: list[OpportunityRow] = []
    worth_planning: list[OpportunityRow] = []

    for opp in opportunities:
        if not fits_profile(opp, profile):
            continue
        if opp.is_scam:
            continue
        # Closed or long-unseen listings don't belong in a "what to apply for" digest.
        if getattr(opp, "status", "active") != "active":
            continue
        if opp.deadline and opp.deadline < today:
            continue

        if opp.deadline and (opp.deadline - today) <= timedelta(days=7):
            closing_soon.append(opp)
        elif opp.first_seen and (today - opp.first_seen.date()) <= timedelta(days=1):
            new_today.append(opp)
        else:
            worth_planning.append(opp)

    lines: list[str] = []
    lines.append("🎯 **TodayTech Daily Digest**")
    lines.append(f"📅 {today.strftime('%B %d, %Y')}\n")

    sections = [
        (
            "⏰ **CLOSING SOON**",
            sorted(closing_soon, key=lambda o: (o.deadline or today, -o.fit_score)),
        ),
        ("🆕 **NEW TODAY**", sorted(new_today, key=lambda o: -o.fit_score)),
        ("📋 **WORTH PLANNING FOR**", sorted(worth_planning, key=lambda o: -o.fit_score)),
    ]
    shown = 0
    for heading, items in sections:
        if not items:
            continue
        lines.append(heading)
        for opp in items[:section_limit]:
            lines.append(_format_item(opp))
        if len(items) > section_limit:
            lines.append(f"  …and {len(items) - section_limit} more on the dashboard\n")
        shown += min(len(items), section_limit)
        lines.append("")

    # Footer
    total = len(closing_soon) + len(new_today) + len(worth_planning)
    lines.append(
        f"📊 {shown} of {total} current opportunities shown "
        f"({len(closing_soon)} closing within 7 days) | Use `details <id>` for more info"
    )

    if unhealthy_sources:
        lines.append(f"⚠️ Unhealthy sources: {', '.join(unhealthy_sources)}")

    return "\n".join(lines)


def _format_item(opp: OpportunityRow) -> str:
    """Format a single digest item."""
    parts: list[str] = []

    # Scam warning
    if opp.is_scam:
        parts.append("🚩")

    # Title
    parts.append(f"  **{opp.title}**")

    # Type and organizer
    type_emoji = _type_emoji(opp.type)
    org = f" by {opp.organizer}" if opp.organizer else ""
    parts.append(f"  {type_emoji} {opp.type.capitalize()}{org}")

    # Deadline
    if opp.deadline:
        days_left = (opp.deadline - date.today()).days
        if days_left <= 0:
            deadline_str = "❌ Expired"
        elif days_left <= 3:
            deadline_str = f"🔴 {opp.deadline} ({days_left}d left)"
        elif days_left <= 7:
            deadline_str = f"🟡 {opp.deadline} ({days_left}d left)"
        else:
            deadline_str = f"🟢 {opp.deadline}"
        parts.append(f"  📅 {deadline_str}")
    else:
        parts.append("  📅 Not stated")

    # Score and eligibility
    score_bar = _score_bar(opp.fit_score)
    parts.append(f"  {score_bar} Score: {opp.fit_score}/100 — {opp.fit_reason}")

    # Eligibility
    elig_emoji = _elig_emoji(opp.eligibility_verdict)
    parts.append(f"  {elig_emoji} {opp.eligibility_verdict}")

    # Link and ID
    link = opp.application_url or opp.source_url
    if link:
        parts.append(f"  🔗 {link}")
    parts.append(f"  🆔 `{opp.external_id[:8]}`")

    return "\n".join(parts) + "\n"


def _type_emoji(type_str: str) -> str:
    return {
        "hackathon": "💻",
        "scholarship": "🎓",
        "internship": "💼",
        "fellowship": "🏛️",
        "grant": "💰",
        "program": "📚",
        "competition": "🏆",
        "ambassador": "📣",
    }.get(type_str, "📌")


def _elig_emoji(verdict: str) -> str:
    return {
        "Eligible": "✅",
        "Likely": "🟢",
        "Check": "🟡",
        "Not eligible": "🔴",
    }.get(verdict, "❓")


def _score_bar(score: int) -> str:
    filled = score // 10
    empty = 10 - filled
    return "█" * filled + "░" * empty
