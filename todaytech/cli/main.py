"""CLI entry point — `todaytech` command with init, scan, and run subcommands.

Usage:
    todaytech init       Interactive onboarding → writes profile.yaml
    todaytech scan       Run a scan and print the digest
    todaytech run        Start the Telegram bot (same as python -m todaytech)
    todaytech digest     Show the latest digest from cache
"""

from __future__ import annotations

import asyncio
import sys
from pathlib import Path

if sys.platform == "win32":
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    if hasattr(sys.stderr, "reconfigure"):
        sys.stderr.reconfigure(encoding="utf-8", errors="replace")

import click
import yaml
from rich.console import Console
from rich.prompt import Prompt

console = Console(force_terminal=True, legacy_windows=False)


@click.group()
@click.version_option(version="0.1.0", prog_name="TodayTech")
def cli() -> None:
    """TodayTech — Personal opportunity-radar agent."""
    pass


# ---------------------------------------------------------------------------
# todaytech init
# ---------------------------------------------------------------------------


@cli.command()
def init() -> None:
    """Interactive onboarding — build your profile.yaml."""
    console.print("\n🚀 [bold cyan]TodayTech Setup Wizard[/bold cyan]\n")
    console.print("I'll ask a few questions to build your profile.\n")
    console.print("You can always edit [bold]profile.yaml[/bold] by hand later.\n")

    profile: dict = {}

    # Personal
    console.print("[bold]── Personal ──[/bold]")
    profile["name"] = Prompt.ask("Your full name")
    profile["country"] = Prompt.ask("Country of residence")
    citizenship = Prompt.ask("Citizenship(s), comma-separated", default=profile["country"])
    profile["citizenship"] = [c.strip() for c in citizenship.split(",")]
    profile["city"] = Prompt.ask("City")

    # Education
    console.print("\n[bold]── Education ──[/bold]")
    profile["university"] = Prompt.ask("University/Institution")
    profile["level"] = Prompt.ask(
        "Level",
        choices=["undergraduate", "masters", "phd", "bootcamp", "self-taught", "graduated"],
        default="undergraduate",
    )
    profile["year"] = int(Prompt.ask("Year of study (or years since graduation)", default="1"))
    profile["field_of_study"] = Prompt.ask("Field of study", default="Computer Science")

    # Skills
    console.print("\n[bold]── Skills & Interests ──[/bold]")
    skills = Prompt.ask("Skills (comma-separated)", default="Python, JavaScript")
    profile["skills"] = [s.strip() for s in skills.split(",")]
    interests = Prompt.ask("Interests (comma-separated)", default="Open Source, AI")
    profile["interests"] = [i.strip() for i in interests.split(",")]
    causes = Prompt.ask("Causes you care about (comma-separated, or skip)", default="")
    profile["causes"] = [c.strip() for c in causes.split(",") if c.strip()]

    # Languages
    console.print("\n[bold]── Languages ──[/bold]")
    languages = []
    while True:
        lang = Prompt.ask("Language (or 'done' to finish)", default="done")
        if lang.lower() == "done":
            break
        level = Prompt.ask(
            f"  {lang} level",
            choices=["native", "fluent", "intermediate", "basic"],
            default="fluent",
        )
        languages.append({"language": lang, "level": level})
    if not languages:
        languages.append({"language": "English", "level": "fluent"})
    profile["languages"] = languages

    # Preferences
    console.print("\n[bold]── Preferences ──[/bold]")
    types_input = Prompt.ask(
        "Opportunity types (comma-separated)",
        default=(
            "hackathon, scholarship, internship, fellowship, grant, program, competition, ambassador"
        ),
    )
    profile["opportunity_types"] = [t.strip() for t in types_input.split(",")]

    regions = Prompt.ask("Regions you can travel to (comma-separated)", default="Global")
    profile["regions"] = [r.strip() for r in regions.split(",")]

    profile["max_application_fee"] = float(
        Prompt.ask("Max application fee (USD, 0 = free only)", default="0")
    )

    # Notification
    console.print("\n[bold]── Notifications ──[/bold]")
    profile["digest_time"] = Prompt.ask("Daily digest time (HH:MM, 24h)", default="08:00")
    profile["timezone"] = Prompt.ask("Your timezone (IANA format)", default="UTC")

    # Scoring
    profile["scoring_weights"] = {
        "eligibility": 40,
        "relevance": 25,
        "benefit": 20,
        "effort": 15,
    }

    # Source packs
    console.print("\n[bold]── Source Packs ──[/bold]")
    packs_dir = Path("sources/packs")
    available_packs = []
    if packs_dir.exists():
        available_packs = [f.stem for f in packs_dir.glob("*.yaml")]
    if available_packs:
        console.print(f"Available packs: {', '.join(available_packs)}")
        packs_input = Prompt.ask("Enable packs (comma-separated, or skip)", default="")
        profile["source_packs"] = [p.strip() for p in packs_input.split(",") if p.strip()]
    else:
        profile["source_packs"] = []

    # Writing samples
    profile["writing_samples"] = []
    profile["cv_path"] = ""

    # Write profile
    profile_path = Path("profile.yaml")
    with open(profile_path, "w", encoding="utf-8") as f:
        yaml.dump(profile, f, default_flow_style=False, allow_unicode=True, sort_keys=False)

    console.print(f"\n✅ [bold green]Profile saved to {profile_path}[/bold green]")
    console.print("\nNext steps:")
    console.print("  1. Edit [bold]profile.yaml[/bold] to fine-tune")
    console.print("  2. Fill in [bold].env[/bold] with your API keys")
    console.print("  3. Run [bold]todaytech run[/bold] or [bold]docker compose up[/bold]")
    console.print("  4. Send [bold]update me[/bold] to your Telegram bot\n")


# ---------------------------------------------------------------------------
# todaytech scan
# ---------------------------------------------------------------------------


@cli.command()
@click.option("--force", is_flag=True, help="Force a fresh scan even if cached")
@click.option("--notify", is_flag=True, help="Send digest notification to configured Telegram user")
def scan(force: bool, notify: bool) -> None:
    """Run a scan and print the digest to stdout (and optionally notify via Telegram)."""
    console.print("🔍 [bold]Running scan...[/bold]\n")

    async def _run() -> None:
        from todaytech.core.config import get_settings, load_profile
        from todaytech.core.database import get_opportunities, get_session, init_db
        from todaytech.core.digest import format_digest
        from todaytech.core.logging import setup_logging
        from todaytech.core.pipeline import run_scan

        settings = get_settings()
        setup_logging(settings.log_level)
        await init_db(settings.database_url)

        result = await run_scan(force=force)
        if "error" in result:
            console.print(f"[red]❌ {result['error']}[/red]")
            return
        if result.get("degraded"):
            console.print(
                f"[bold red]⚠️  Scan degraded:[/bold red] {result['degraded_reason']}\n"
                "   Listings were saved, but deadlines and eligibility are missing for most "
                "of them.\n   Run [bold]todaytech doctor[/bold] to see which provider is failing.\n"
            )

        async with get_session() as session:
            opportunities = await get_opportunities(session, limit=None)

        digest = format_digest(
            opportunities,
            unhealthy_sources=result.get("unhealthy_sources", []),
            profile=load_profile(settings.profile_path),
        )
        console.print(digest)

        if notify:
            await _notify_telegram(settings, digest)

    asyncio.run(_run())


async def _notify_telegram(settings, text: str) -> None:
    """Send a digest to the configured Telegram chat and report the outcome."""
    from todaytech.core.notify import send_telegram

    if not (settings.telegram_bot_token and settings.telegram_user_id):
        console.print(
            "\n[yellow]⚠️ Cannot send notification: TELEGRAM_BOT_TOKEN or TELEGRAM_USER_ID "
            "not configured.[/yellow]"
        )
        return
    try:
        ok, message = await send_telegram(
            settings.telegram_bot_token, settings.telegram_user_id, text
        )
    except Exception as exc:
        console.print(f"\n[yellow]⚠️ Telegram notification error: {exc}[/yellow]")
        return
    colour = "green" if ok else "yellow"
    console.print(f"\n📲 [{colour}]{message}[/{colour}]")


# ---------------------------------------------------------------------------
# todaytech cv
# ---------------------------------------------------------------------------


@cli.command()
@click.argument("path", required=False, type=click.Path(exists=True, dir_okay=False))
@click.option("--refresh", is_flag=True, help="Re-read the CV even if it hasn't changed")
def cv(path: str | None, refresh: bool) -> None:
    """Add your CV (PDF, DOCX, Markdown or text) and show what was read from it.

    The file is copied to data/cv/ (gitignored) and cv_path is set in profile.yaml.
    Its text is sent to your configured AI model once to extract the facts.
    """
    from todaytech.apply.cv import (
        cv_summary_for_prompt,
        load_cv_profile,
        set_profile_cv_path,
        store_uploaded_cv,
    )
    from todaytech.core.config import get_settings, load_profile
    from todaytech.core.llm import create_llm_client_from_settings

    settings = get_settings()
    if path:
        source = Path(path)
        try:
            stored = store_uploaded_cv(source.name, source.read_bytes())
        except ValueError as exc:
            console.print(f"[red]❌ {exc}[/red]")
            return
        set_profile_cv_path(settings.profile_path, stored.as_posix())
        console.print(f"📄 Saved to [bold]{stored}[/bold] and set cv_path in profile.yaml")

    profile = load_profile(settings.profile_path)
    if profile is None or not profile.cv_path:
        console.print("No CV configured. Run [bold]todaytech cv path/to/cv.pdf[/bold].")
        return

    console.print("🔎 Reading CV...")
    parsed = asyncio.run(
        load_cv_profile(profile, create_llm_client_from_settings(settings), refresh=refresh)
    )
    if parsed is None:
        console.print(
            "[yellow]⚠️ The CV couldn't be read. Check `todaytech doctor` (AI provider) and that "
            "the file has selectable text.[/yellow]"
        )
        return
    console.print(
        f"\n✅ [bold]{len(parsed.experience)}[/bold] roles, [bold]{len(parsed.projects)}[/bold] "
        f"projects, [bold]{len(parsed.skills)}[/bold] skills, "
        f"[bold]{len(parsed.achievements)}[/bold] achievements\n"
    )
    console.print(cv_summary_for_prompt(parsed), markup=False)


# ---------------------------------------------------------------------------
# todaytech rescore
# ---------------------------------------------------------------------------


@cli.command()
def rescore() -> None:
    """Re-judge stored listings against your current profile (no collecting, few AI calls).

    Run this after editing profile.yaml so eligibility and scores reflect the change.
    """

    async def _run() -> dict[str, int]:
        from todaytech.core.config import get_settings
        from todaytech.core.database import init_db
        from todaytech.core.logging import setup_logging
        from todaytech.core.pipeline import rescore_listings

        settings = get_settings()
        setup_logging(settings.log_level)
        await init_db(settings.database_url)
        return await rescore_listings()

    console.print("⚖️  [bold]Re-scoring current listings against your profile...[/bold]")
    result = asyncio.run(_run())
    if result.get("error"):
        console.print("[red]❌ Profile not found. Run `todaytech init` first.[/red]")
        return
    console.print(f"✅ Re-scored {result['rescored']} of {result['total']} active listings.")


# ---------------------------------------------------------------------------
# todaytech doctor
# ---------------------------------------------------------------------------


@cli.command()
def doctor() -> None:
    """Check that each configured LLM provider and model actually answers."""
    from rich.table import Table

    from todaytech.core.config import get_settings
    from todaytech.core.llm import _describe_error, create_llm_client_from_settings

    settings = get_settings()
    llm = create_llm_client_from_settings(settings)

    async def _check() -> list[tuple[str, str, bool, str]]:
        rows = []
        for name, model in llm.providers:
            try:
                reply = await llm.call_provider(name, "Reply with the single word OK.")
                rows.append((name, model, True, reply.strip()[:40]))
            except Exception as exc:
                rows.append((name, model, False, _describe_error(exc)))
        return rows

    console.print("\n🩺 [bold]TodayTech doctor[/bold]\n")
    rows = asyncio.run(_check())

    table = Table(title="LLM providers (tried in this order)")
    table.add_column("Provider")
    table.add_column("Model")
    table.add_column("Status")
    table.add_column("Detail", overflow="fold")
    for name, model, ok, detail in rows:
        table.add_row(name, model, "[green]OK[/green]" if ok else "[red]FAIL[/red]", detail)
    console.print(table)

    if not any(ok for _, _, ok, _ in rows):
        console.print(
            "\n[bold red]No LLM provider works.[/bold red] Scans will store listings without "
            "deadlines or eligibility.\nFix a key, or set a current model in .env "
            "(GEMINI_MODEL, GROQ_MODEL, OPENROUTER_MODEL, OLLAMA_MODEL)."
        )
    elif not rows[0][2]:
        console.print(
            f"\n[yellow]{rows[0][0]} (first choice) is failing; scans fall back to the next "
            "working provider.[/yellow]"
        )

    search = settings.available_search_providers
    console.print(
        f"\n🔎 Search providers configured: {', '.join(search) if search else '[red]none[/red]'}"
    )
    tg = bool(settings.telegram_bot_token and settings.telegram_user_id)
    console.print(f"📲 Telegram delivery: {'configured' if tg else 'not configured (optional)'}")

    from todaytech.core.config import load_profile

    profile = load_profile(settings.profile_path)
    if profile is None:
        console.print("👤 Profile: [red]missing[/red] — run [bold]todaytech init[/bold]\n")
    elif profile.placeholder_fields:
        console.print(
            f"👤 Profile: [yellow]{', '.join(profile.placeholder_fields)} not set[/yellow] "
            "(still the example placeholder). Country-restricted listings can't be matched "
            "until you fill these in profile.yaml.\n"
        )
    else:
        console.print(f"👤 Profile: {profile.country}, {profile.level}\n")


# ---------------------------------------------------------------------------
# todaytech sources
# ---------------------------------------------------------------------------


@cli.command()
@click.option("--timeout", default=60, help="Seconds to wait for each source")
def sources(timeout: int) -> None:
    """Probe every keyless/configured collector once and report what it returns.

    Search APIs are skipped (each probe would spend paid credits).
    """
    from rich.table import Table

    from todaytech.collectors import get_all_collectors
    from todaytech.collectors.search import SearchCollector
    from todaytech.core.config import get_settings
    from todaytech.core.dates import parse_date

    settings = get_settings()
    collectors = [c for c in get_all_collectors(settings) if not isinstance(c, SearchCollector)]

    async def _probe(collector) -> tuple[str, str, int, int, str]:
        try:
            items = await asyncio.wait_for(collector.collect([]), timeout)
        except Exception as exc:
            return collector.name, "FAIL", 0, 0, f"{type(exc).__name__}: {str(exc)[:120]}"
        dated = sum(1 for i in items if parse_date(i.get("deadline")))
        status = "OK" if items else "EMPTY"
        sample = items[0].get("title", "")[:50] if items else ""
        return collector.name, status, len(items), dated, sample

    async def _run() -> list[tuple[str, str, int, int, str]]:
        return list(await asyncio.gather(*(_probe(c) for c in collectors)))

    console.print("\n📡 [bold]Probing sources...[/bold]\n")
    table = Table(title="Collectors (search APIs not probed)")
    for col in ("Source", "Status", "Items", "With deadline", "Sample / error"):
        table.add_column(col, overflow="fold")
    colour = {"OK": "green", "EMPTY": "yellow", "FAIL": "red"}
    for name, status, n, dated, detail in asyncio.run(_run()):
        table.add_row(name, f"[{colour[status]}]{status}[/]", str(n), str(dated), detail)
    console.print(table)


# ---------------------------------------------------------------------------
# todaytech run
# ---------------------------------------------------------------------------


@cli.command()
def run() -> None:
    """Start the Telegram bot (main application)."""
    from todaytech.__main__ import main

    main()


# ---------------------------------------------------------------------------
# todaytech digest
# ---------------------------------------------------------------------------


@cli.command()
@click.option("--notify", is_flag=True, help="Send digest notification to configured Telegram user")
def digest(notify: bool) -> None:
    """Show the latest digest from the database (and optionally send to Telegram)."""

    async def _run() -> None:
        from todaytech.core.config import get_settings, load_profile
        from todaytech.core.database import get_opportunities, get_session, init_db
        from todaytech.core.digest import format_digest
        from todaytech.core.logging import setup_logging

        settings = get_settings()
        setup_logging(settings.log_level)
        await init_db(settings.database_url)

        async with get_session() as session:
            opportunities = await get_opportunities(session, limit=None)

        if not opportunities:
            console.print("📭 No opportunities in database. Run [bold]todaytech scan[/bold] first.")
            return

        digest_text = format_digest(opportunities, profile=load_profile(settings.profile_path))
        console.print(digest_text)

        if notify:
            await _notify_telegram(settings, digest_text)

    asyncio.run(_run())


# ---------------------------------------------------------------------------
# todaytech web
# ---------------------------------------------------------------------------


@cli.command()
@click.option("--host", default="127.0.0.1", help="Host address to bind to")
@click.option("--port", default=8000, help="Port to listen on")
def web(host: str, port: int) -> None:
    """Start the TodayTech Web Dashboard."""
    import uvicorn

    console.print(
        f"\n🚀 [bold green]Starting TodayTech Web Dashboard[/bold green] at http://{host}:{port}\n"
    )
    uvicorn.run("todaytech.web.app:create_app", host=host, port=port, factory=True, reload=False)


if __name__ == "__main__":
    cli()
