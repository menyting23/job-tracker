"""`jt` command-line interface."""

from __future__ import annotations

import logging
from datetime import date
from pathlib import Path
from typing import Annotated

import typer
from sqlalchemy import select

from jobtracker.config import ROOT, get_settings
from jobtracker.db import session_scope
from jobtracker.models import Application, JobPosting
from jobtracker.services import discovery, ingest
from jobtracker.stages import EventType, Source

app = typer.Typer(help="Job application tracker", no_args_is_help=True, add_completion=False)

DEMO_SEED = ROOT / "data" / "demo_seed.csv"


def _parse_date(value: str | None) -> date | None:
    return date.fromisoformat(value) if value else None


# ---------------------------------------------------------------- applications


@app.command()
def add(
    company: str,
    role: str,
    source: Annotated[Source, typer.Option("--source", "-s")] = Source.other,
    resume: Annotated[str | None, typer.Option("--resume", "-r", help="Resume version")] = None,
    applied: Annotated[str | None, typer.Option(help="YYYY-MM-DD (default today)")] = None,
    location: Annotated[str | None, typer.Option("--location", "-l")] = None,
    url: Annotated[str | None, typer.Option("--url", "-u")] = None,
    salary: Annotated[str | None, typer.Option()] = None,
    notes: Annotated[str | None, typer.Option("--notes", "-n")] = None,
    saved: Annotated[bool, typer.Option(help="Log as 'saved' instead of 'applied'")] = False,
    force: Annotated[bool, typer.Option(help="Allow a duplicate")] = False,
):
    """Quick-add an application (logs an 'applied' event)."""
    with session_scope() as s:
        try:
            a = ingest.quick_add(
                s,
                company=company,
                role=role,
                source=source,
                resume_version=resume,
                applied_date=_parse_date(applied),
                location=location,
                job_url=url,
                salary_range=salary,
                notes=notes,
                initial_event=EventType.saved if saved else EventType.applied,
                allow_duplicate=force,
            )
        except ingest.DuplicateApplicationError as exc:
            typer.secho(f"{exc}. Use --force to add anyway.", fg="yellow")
            raise typer.Exit(1) from exc
        typer.secho(f"Added #{a.id}: {a.company} / {a.role} [{a.current_stage}]", fg="green")


@app.command()
def event(
    application_id: int,
    event_type: EventType,
    on: Annotated[str | None, typer.Option("--date", "-d", help="YYYY-MM-DD")] = None,
    notes: Annotated[str | None, typer.Option("--notes", "-n")] = None,
):
    """Log a stage event, e.g. `jt event 3 interview -d 2026-12-05`."""
    with session_scope() as s:
        try:
            ev = ingest.add_event(s, application_id, event_type, _parse_date(on), notes)
        except ingest.NotFoundError as exc:
            typer.secho(str(exc), fg="red")
            raise typer.Exit(1) from exc
        a = s.get(Application, application_id)
        typer.secho(
            f"#{a.id} {a.company}: {ev.event_type} on {ev.event_date} -> stage {a.current_stage}",
            fg="green",
        )


@app.command("list")
def list_(
    stage: Annotated[str | None, typer.Option("--stage")] = None,
    limit: Annotated[int, typer.Option("--limit", "-n")] = 30,
):
    """List recent applications."""
    with session_scope() as s:
        stmt = select(Application).order_by(Application.applied_date.desc(), Application.id.desc())
        if stage:
            stmt = stmt.where(Application.current_stage == stage)
        rows = s.scalars(stmt.limit(limit)).all()
        if not rows:
            typer.echo("No applications yet. Try `jt add` or `jt seed`.")
            return
        typer.echo(f"{'ID':>4}  {'APPLIED':10}  {'STAGE':17}  {'SOURCE':12}  COMPANY / ROLE")
        for a in rows:
            typer.echo(
                f"{a.id:>4}  {a.applied_date!s:10}  {(a.current_stage or '-'):17}  "
                f"{a.source:12}  {a.company} / {a.role}"
            )


@app.command()
def show(application_id: int):
    """Show an application and its event history."""
    with session_scope() as s:
        a = s.get(Application, application_id)
        if a is None:
            typer.secho("Not found", fg="red")
            raise typer.Exit(1)
        typer.echo(f"#{a.id} {a.company} / {a.role}  [{a.current_stage}]")
        typer.echo(f"  source={a.source} resume={a.resume_version} location={a.location}")
        if a.job_url:
            typer.echo(f"  {a.job_url}")
        for e in a.events:
            typer.echo(f"  {e.event_date}  {e.event_type}" + (f"  - {e.notes}" if e.notes else ""))


@app.command("import")
def import_(path: Path):
    """Import applications from a CSV file."""
    with session_scope() as s, path.open(encoding="utf-8-sig") as fh:
        r = ingest.import_csv(s, fh)
    typer.secho(f"created={r.created} duplicates_skipped={r.skipped_duplicates}", fg="green")
    for err in r.errors:
        typer.secho(f"  {err}", fg="yellow")


@app.command()
def seed(path: Path = DEMO_SEED):
    """Load synthetic demo data (safe to re-run; duplicates are skipped)."""
    import_(path)


# ---------------------------------------------------------------- discovery


@app.command()
def discover(
    dry_run: Annotated[
        bool, typer.Option(help="Score and print; no Telegram, no DB writes")
    ] = False,
    rescore: Annotated[bool, typer.Option(help="Re-score unsent postings")] = False,
    verbose: Annotated[bool, typer.Option("--verbose", "-v")] = False,
):
    """Fetch new postings, score them against your CV, send the Telegram digest."""
    logging.basicConfig(level=logging.INFO if verbose else logging.WARNING)
    with session_scope() as s:
        report = discovery.run_discovery(s, send=not dry_run, rescore=rescore)
        typer.echo(report.summary())
        if report.filter_reasons:
            typer.echo(f"filter reasons: {report.filter_reasons}")
        for w in report.warnings:
            typer.secho(f"warning: {w}", fg="yellow")
        for p in report.digest:
            typer.echo(f"  [{p.score:5.1f}] #{p.id} {p.title} | {p.company} | {p.location}")
            if p.score_reason:
                typer.echo(f"          {p.score_reason}")
        if dry_run:
            s.rollback()
            typer.secho("dry run: nothing saved or sent", fg="cyan")


@app.command()
def postings(
    status: Annotated[str | None, typer.Option()] = None,
    limit: Annotated[int, typer.Option("--limit", "-n")] = 20,
):
    """List discovered postings (highest score first)."""
    with session_scope() as s:
        stmt = select(JobPosting).order_by(JobPosting.score.desc().nulls_last())
        if status:
            stmt = stmt.where(JobPosting.status == status)
        for p in s.scalars(stmt.limit(limit)):
            score = f"{p.score:5.1f}" if p.score is not None else "  -  "
            typer.echo(f"[{score}] #{p.id:<5} {p.status:9} {p.title} | {p.company} | {p.location}")
        typer.echo(f"totals: {discovery.posting_stats(s)}")


@app.command()
def apply(posting_id: int):
    """Turn a discovered posting into an application (source=discovered)."""
    with session_scope() as s:
        try:
            a = discovery.apply_to_posting(s, posting_id)
        except LookupError as exc:
            typer.secho(str(exc), fg="red")
            raise typer.Exit(1) from exc
        except ingest.DuplicateApplicationError as exc:
            typer.secho(str(exc), fg="yellow")
            raise typer.Exit(1) from exc
        typer.secho(f"Applied: application #{a.id} {a.company} / {a.role}", fg="green")


@app.command()
def dismiss(posting_id: int):
    """Hide a discovered posting."""
    with session_scope() as s:
        try:
            discovery.dismiss_posting(s, posting_id)
        except LookupError as exc:
            typer.secho(str(exc), fg="red")
            raise typer.Exit(1) from exc
    typer.secho(f"Dismissed posting #{posting_id}", fg="green")


# ---------------------------------------------------------------- setup helpers


def _set_env_var(key: str, value: str, env_path: Path = ROOT / ".env") -> None:
    lines = env_path.read_text().splitlines() if env_path.exists() else []
    out, done = [], False
    for line in lines:
        if line.split("=", 1)[0].strip() == key:
            out.append(f"{key}={value}")
            done = True
        else:
            out.append(line)
    if not done:
        out.append(f"{key}={value}")
    env_path.write_text("\n".join(out) + "\n")


@app.command("telegram-chat-id")
def telegram_chat_id(save: Annotated[bool, typer.Option(help="Write to .env")] = True):
    """Find your chat id (message the bot first)."""
    from jobtracker.notify.telegram import get_chat_ids

    token = get_settings().telegram_bot_token
    if not token:
        typer.secho("TELEGRAM_BOT_TOKEN missing in .env", fg="red")
        raise typer.Exit(1)
    try:
        chats = get_chat_ids(token)
    except Exception as exc:
        typer.secho(
            f"{exc}\nIf the webhook is active, chat ids are in the telegram_updates table.",
            fg="yellow",
        )
        raise typer.Exit(1) from exc
    if not chats:
        typer.secho("No messages yet: send any message to your bot, then retry.", fg="yellow")
        raise typer.Exit(1)
    for c in chats:
        typer.echo(f"chat_id={c['chat_id']} name={c['name']} type={c['type']}")
    if save and len(chats) == 1:
        _set_env_var("TELEGRAM_CHAT_ID", str(chats[0]["chat_id"]))
        typer.secho("Saved TELEGRAM_CHAT_ID to .env", fg="green")


@app.command("telegram-test")
def telegram_test():
    """Send a test message."""
    from jobtracker.notify.telegram import send_message

    s = get_settings()
    send_message(s.telegram_bot_token, s.telegram_chat_id, "<b>job-tracker</b>: test message OK")
    typer.secho("Sent", fg="green")


@app.command("gmail-auth")
def gmail_auth():
    """One-time Google consent; stores GMAIL_REFRESH_TOKEN in .env."""
    from jobtracker.fetchers.linkedin_email import run_oauth_flow

    s = get_settings()
    cid = s.gmail_client_id or typer.prompt("Google OAuth client id")
    secret = s.gmail_client_secret or typer.prompt("Google OAuth client secret", hide_input=True)
    token = run_oauth_flow(cid, secret)
    _set_env_var("GMAIL_CLIENT_ID", cid)
    _set_env_var("GMAIL_CLIENT_SECRET", secret)
    _set_env_var("GMAIL_REFRESH_TOKEN", token)
    typer.secho("Saved Gmail credentials to .env", fg="green")


@app.command("gmail-check")
def gmail_check(limit: int = 5):
    """Parse recent LinkedIn alert emails and print what was found."""
    from jobtracker.fetchers import linkedin_email

    found = linkedin_email.fetch(get_settings(), max_messages=limit)
    typer.echo(f"{len(found)} postings parsed")
    for p in found[:30]:
        typer.echo(f"  {p.title} | {p.company} | {p.location} | {p.url}")


@app.command("fetch-descriptions")
def fetch_descriptions(
    limit: Annotated[int, typer.Option("--limit", "-n")] = 50,
    retry_failed: Annotated[bool, typer.Option(help="Also retry postings marked failed")] = True,
):
    """Fetch LinkedIn job descriptions for matched postings (best effort, slow)."""
    logging.basicConfig(level=logging.WARNING)
    with session_scope() as s:
        r = discovery.catch_up_descriptions(s, limit=limit, retry_failed=retry_failed)
        typer.echo(
            f"fetched={r.descriptions_fetched} blocked={r.descriptions_blocked} "
            f"still_pending={r.descriptions_pending} rescored={r.scored}"
        )
        for w in r.warnings:
            typer.secho(f"warning: {w}", fg="yellow")


@app.command()
def skills(
    backfill: Annotated[bool, typer.Option(help="Extract skills for all matched postings")] = False,
    send: Annotated[bool, typer.Option(help="Send the weekly report to Telegram")] = False,
    role: Annotated[str | None, typer.Option(help="Only postings matched to this role")] = None,
    min_score: Annotated[float | None, typer.Option()] = None,
    refresh_cv: Annotated[bool, typer.Option(help="Re-extract skills from the CV")] = False,
    top: Annotated[int, typer.Option("--top", "-n")] = 15,
    include_soft: Annotated[bool, typer.Option(help="Include soft skills/languages")] = False,
    panel_brief: Annotated[
        Path | None,
        typer.Option("--panel-brief", help="Write a target-job brief for /hiring-panel"),
    ] = None,
):
    """Skills gap: what matched postings ask for that your CV lacks."""
    from jobtracker.profile import load_profile
    from jobtracker.services import skills as sk

    logging.basicConfig(level=logging.WARNING)
    settings = get_settings()
    cv_text = load_profile(settings).cv_text
    warnings: list[str] = []
    with session_scope() as s:
        if backfill:
            todo = sk.postings_needing_skills(s)
            n = sk.extract_posting_skills(s, todo, settings, warnings, commit=True)
            typer.echo(f"extracted skills for {n} postings")
        if refresh_cv:
            sk.get_cv_skills(s, cv_text, settings, warnings, refresh=True)
        if send:
            sk.send_weekly_report(s, settings, cv_text, warnings)
            typer.secho("Weekly skills report sent", fg="green")
        report, cv, covered = sk.build_gap_report(
            s, settings, cv_text, warnings, role=role, min_score=min_score
        )
        if panel_brief:
            pdf = ROOT / "profile" / "Menila_Ting_Resume_AIE.pdf"
            panel_brief.write_text(
                sk.panel_brief(s, report, str(pdf) if pdf.exists() else None), encoding="utf-8"
            )
            typer.secho(f"Wrote {panel_brief}", fg="green")
            typer.echo(f"Next, in opencode: /hiring-panel {pdf} {panel_brief.resolve()}")
    for w in warnings:
        typer.secho(f"warning: {w}", fg="yellow")
    typer.echo(
        f"{report.postings} matched postings ({report.postings_with_description} with "
        f"descriptions); CV skills: {len(cv)}"
        + (f"; fuzzy-covered: {', '.join(sorted(covered))}" if covered else "")
    )
    typer.secho("\nMissing from your CV, not answered yet (weighted share):", bold=True)
    for r in (
        report.unknown(top=top) if not include_soft else report.missing(include_soft=True, top=top)
    ):
        roles = ", ".join(f"{k}:{v}" for k, v in sorted(r.by_role.items(), key=lambda x: -x[1]))
        typer.echo(
            f"  {r.share:5.0%}  {r.skill:<28} {r.postings:>3} postings, "
            f"{r.required} required  [{roles}]"
        )
    for title, rows in [
        ("\nYou have these, but your CV doesn't show them:", report.add_to_cv()),
        ("\nIn your skills list, but no bullet proves them:", report.listed_only()),
        ("\nReal gaps to learn:", report.to_learn()),
    ]:
        if rows:
            typer.secho(title, bold=True)
            for r in rows:
                typer.echo(f"  {r.share:5.0%}  {r.skill:<28} {r.detail or ''}")
                if r.bullet:
                    typer.echo(f"         suggested: {r.bullet}")
    typer.secho("\nIn demand and on your CV:", bold=True)
    for r in report.strengths(top=10):
        typer.echo(f"  {r.share:5.0%}  {r.skill:<28} {r.postings:>3} postings")


@app.command()
def stats(
    stale_days: Annotated[int, typer.Option(help="Follow-up threshold")] = 7,
    ghost_days: Annotated[int, typer.Option(help="Ghosted threshold")] = 30,
):
    """Pipeline summary: response rate, funnel, rates by source."""
    import pandas as pd

    from jobtracker.analytics import loaders
    from jobtracker.analytics import metrics as m
    from jobtracker.db import get_engine

    apps, events, _ = loaders.load_db(get_engine())
    s = m.summarize(apps, events, date.today(), ghost_days=ghost_days, stale_days=stale_days)
    k = m.kpis(s)
    n = k["applications"]
    typer.echo(f"Applications: {n} (+{k['saved_only']} saved)")
    if not n:
        return
    typer.echo(f"Response rate:  {m.fmt_rate(k['replied'], n)}")
    typer.echo(f"Interview rate: {m.fmt_rate(k['interviewed'], n)}")
    typer.echo(f"Offers: {k['offers']}   Active: {k['active']}   Ghosted: {k['ghosted']}")
    if k["median_days_to_reply"] is not None:
        typer.echo(f"Median days to reply: {k['median_days_to_reply']:.0f}")
    typer.secho("\nFunnel", bold=True)
    for r in m.funnel(s).itertuples():
        conv = f"  ({r.conversion:.0%} of previous)" if pd.notna(r.conversion) else ""
        typer.echo(f"  {r.label:<17} {r.count:>4}{conv}")
    typer.secho("\nResponse rate by source", bold=True)
    for r in m.rate_by(s, "source").itertuples():
        flag = "  (small sample)" if r.small_sample else ""
        typer.echo(f"  {r.source:<13} {r.label:>14}{flag}")
    st = m.stale(s)
    if len(st):
        typer.secho(f"\nNeeds a follow-up ({stale_days}+ days quiet)", bold=True)
        for r in st.itertuples():
            typer.echo(f"  #{r.id} {r.company} / {r.role}: {r.days_since_activity} days")


@app.command()
def dashboard(demo: Annotated[bool, typer.Option(help="Synthetic data only")] = False):
    """Launch the Streamlit dashboard."""
    import os
    import subprocess
    import sys

    env = {**os.environ, **({"JT_DEMO_ONLY": "1"} if demo else {})}
    raise typer.Exit(
        subprocess.call(
            [sys.executable, "-m", "streamlit", "run", str(ROOT / "app" / "dashboard.py")], env=env
        )
    )


@app.command("telegram-sync")
def telegram_sync():
    """Backup for bot commands: handle any Telegram messages the webhook missed."""
    from jobtracker import bot

    with session_scope() as s:
        r = bot.sync(s, get_settings())
    typer.echo(r.summary())
    for e in r.errors:
        typer.secho(f"warning: {e}", fg="yellow")


@app.command("telegram-webhook")
def telegram_webhook(
    set_: Annotated[
        bool, typer.Option("--set", help="Point Telegram at TELEGRAM_WEBHOOK_URL")
    ] = False,
    delete: Annotated[
        bool, typer.Option(help="Remove the webhook (falls back to daily polling)")
    ] = False,
):
    """Show, set or delete the Telegram webhook."""
    import httpx

    from jobtracker import bot

    s = get_settings()
    with httpx.Client(timeout=30) as client:
        if set_:
            bot.set_webhook(s, client)
            typer.secho("Webhook set", fg="green")
        if delete:
            bot.api(s.telegram_bot_token, "deleteWebhook", client, drop_pending_updates=False)
            typer.secho("Webhook deleted", fg="green")
        info = bot.webhook_info(s, client)
    typer.echo(
        f"url={info.get('url') or '-'} pending={info.get('pending_update_count')} "
        f"last_error={info.get('last_error_message') or '-'}"
    )


# ---------------------------------------------------------------- reminders (Phase 4)


@app.command()
def reminders(
    on: Annotated[str | None, typer.Option("--date", help="Evaluate as of YYYY-MM-DD")] = None,
    all_: Annotated[bool, typer.Option("--all", help="Include snoozed / recently shown")] = False,
):
    """Refresh and list follow-up reminders."""
    import html as _html
    import re as _re

    from jobtracker import reminders as rem

    today = _parse_date(on) or rem.today_sgt()
    cfg = rem.RuleConfig.from_settings(get_settings())
    with session_scope() as s:
        res = rem.sync(s, today, cfg)
        typer.echo(f"created={res.created} updated={res.updated} closed={res.superseded}")
        if all_:
            from jobtracker.models import Reminder

            rows = s.scalars(select(Reminder).where(Reminder.status != "done")).all()
        else:
            rows = rem.select_due(s, today, cfg)
        if not rows:
            typer.echo("No follow-ups due.")
        for r in rows:
            snooze = f" (snoozed to {r.snoozed_until})" if r.snoozed_until else ""
            typer.echo(f"#{r.id:<4} {r.rule_triggered:<15} app #{r.application_id}{snooze}")
            plain = _html.unescape(_re.sub(r"<[^>]+>", "", rem.render(r)))
            typer.echo("      " + plain.replace("\n", "\n      "))


def _reminder_sql(fn: str, reminder_id: int) -> None:
    from sqlalchemy import text as _text

    from jobtracker import reminders as rem

    with session_scope() as s:
        reply = s.execute(
            _text(f"SELECT {fn}(:i, :d)"), {"i": reminder_id, "d": rem.today_sgt()}
        ).scalar()
    typer.echo(reply.replace("<b>", "").replace("</b>", ""))


@app.command()
def done(reminder_id: int):
    """Mark a reminder done (logs a follow-up for follow-up reminders)."""
    _reminder_sql("jt_reminder_done", reminder_id)


@app.command()
def snooze(reminder_id: int):
    """Hide a reminder for 3 days."""
    _reminder_sql("jt_reminder_snooze", reminder_id)


@app.command()
def ghost(reminder_id: int):
    """Close the reminder's application as ghosted."""
    _reminder_sql("jt_reminder_ghost", reminder_id)


@app.command()
def evidence(
    skill: Annotated[str | None, typer.Argument(help="Skill name; omit to list")] = None,
    status: Annotated[str | None, typer.Argument(help="have | partial | none")] = None,
    detail: Annotated[str | None, typer.Option(help="Where and what you did")] = None,
    bullet: Annotated[str | None, typer.Option(help="Suggested CV bullet")] = None,
):
    """Record or list what you have for a skill gap (same as /have in Telegram)."""
    from sqlalchemy import text as _text

    from jobtracker.models import SkillEvidence

    with session_scope() as s:
        if skill and status:
            if status not in ("have", "partial", "none"):
                typer.secho("status must be have, partial or none", fg="red")
                raise typer.Exit(1)
            reply = s.execute(
                _text("SELECT jt_evidence_set(:k, :st, :d)"),
                {"k": skill, "st": status, "d": detail},
            ).scalar()
            e = s.scalars(
                select(SkillEvidence).where(SkillEvidence.skill_key == skill.lower())
            ).first()
            if e is not None:
                e.source = "cli"
                if bullet:
                    e.bullet = bullet
            typer.echo(reply.replace("<b>", "").replace("</b>", ""))
        for e in s.scalars(select(SkillEvidence).order_by(SkillEvidence.skill)):
            typer.echo(f"#{e.id:<3} {e.skill:<16} {e.status:<8} {e.detail or ''}")
            if e.bullet:
                typer.echo(f"     bullet: {e.bullet}")


if __name__ == "__main__":
    app()
