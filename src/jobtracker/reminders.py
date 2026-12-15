"""Follow-up reminders (Phase 4): rule engine.

Rules (handover §8; thresholds configurable via settings):
  follow_up       applied, no reply and no activity for 7 days
  check_in        recruiter screen / assessment, no update for 5 days
  thank_you       interview done, no update for 3 days
  ghost           no activity for 30 days -> propose marking as ghosted (confirm manually)
  interview_prep  an interview is dated tomorrow or today (log it with a future date)

A reminder is keyed by (application, rule, triggering stage event), so it is created
once per stage. Reminders that no longer apply (stage changed, follow-up logged,
interview passed) are closed as 'superseded'. Due reminders are shown in the daily
digest and repeat every `repeat_days` until handled (/done_N, /snooze_N, /ghost_N).
"""

from __future__ import annotations

import html
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

from sqlalchemy import select
from sqlalchemy.orm import Session, selectinload

from jobtracker.config import Settings
from jobtracker.models import Application, Event, Reminder

SGT = ZoneInfo("Asia/Singapore")
CLOSED = {"rejected", "withdrawn", "ghosted", "offer"}
RULE_ORDER = {"interview_prep": 0, "thank_you": 1, "check_in": 2, "follow_up": 3, "ghost": 4}


def today_sgt() -> date:
    return datetime.now(SGT).date()


@dataclass(frozen=True)
class RuleConfig:
    applied_days: int = 7
    screen_days: int = 5
    interview_days: int = 3
    ghost_days: int = 30
    repeat_days: int = 3

    @classmethod
    def from_settings(cls, s: Settings) -> RuleConfig:
        return cls(
            applied_days=s.reminder_applied_days,
            screen_days=s.reminder_screen_days,
            interview_days=s.reminder_interview_days,
            ghost_days=s.reminder_ghost_days,
            repeat_days=s.reminder_repeat_days,
        )


@dataclass(frozen=True)
class Ev:
    id: int
    type: str
    date: date
    notes: str | None = None


@dataclass(frozen=True)
class Due:
    application_id: int
    rule: str
    trigger_key: str
    due_date: date
    detail: str


def _days(n: int) -> str:
    return f"{n} day{'s' if n != 1 else ''}"


def evaluate(
    application_id: int, events: list[Ev], today: date, cfg: RuleConfig = RuleConfig()
) -> list[Due]:
    """Reminders due for one application on `today` (pure; no DB)."""
    out: list[Due] = []
    upcoming = [
        e for e in events if e.type == "interview" and today <= e.date <= today + timedelta(1)
    ]
    for e in upcoming:
        when = "today" if e.date == today else f"tomorrow ({e.date:%a %d %b})"
        note = f" Notes: {e.notes}" if e.notes else ""
        out.append(Due(application_id, "interview_prep", f"e{e.id}", e.date - timedelta(1),
                       f"Interview {when}. Review the job post, your stories and questions to ask."
                       f"{note}"))  # fmt: skip
    past = [e for e in events if e.date <= today]
    stages = [e for e in past if e.type != "followup_sent"]
    if not stages:
        return out
    last = max(stages, key=lambda e: (e.date, e.id))
    if last.type in CLOSED or last.type == "saved":
        return out
    if any(e.type == "interview" and e.date > today for e in events):
        return out  # something is scheduled; nothing to chase
    last_activity = max(e.date for e in past)
    quiet = (today - last_activity).days
    key = f"e{last.id}"
    # Only mention last activity when it differs from the stage date (e.g. a follow-up).
    since = f" (last activity {_days(quiet)} ago)" if last_activity != last.date else ""
    if quiet >= cfg.ghost_days:
        out.append(Due(application_id, "ghost", key, last_activity + timedelta(cfg.ghost_days),
                       f"No reply or update for {_days(quiet)}. Mark as ghosted?"))  # fmt: skip
    elif last.type == "applied" and quiet >= cfg.applied_days:
        out.append(Due(application_id, "follow_up", key,
                       last_activity + timedelta(cfg.applied_days),
                       f"Applied {_days((today - last.date).days)} ago, no reply{since}. "
                       "Send a polite follow-up."))  # fmt: skip
    elif last.type in ("recruiter_screen", "assessment") and quiet >= cfg.screen_days:
        what = "Recruiter screen" if last.type == "recruiter_screen" else "Assessment"
        out.append(Due(application_id, "check_in", key,
                       last_activity + timedelta(cfg.screen_days),
                       f"{what} {_days((today - last.date).days)} ago, no update{since}. "
                       "Check in with the recruiter."))  # fmt: skip
    elif last.type == "interview" and quiet >= cfg.interview_days:
        out.append(Due(application_id, "thank_you", key,
                       last_activity + timedelta(cfg.interview_days),
                       f"Interview {_days((today - last.date).days)} ago, no update{since}. "
                       "Send a thank-you note or a nudge."))  # fmt: skip
    return out


# ---------------------------------------------------------------- DB


@dataclass
class SyncResult:
    created: int = 0
    updated: int = 0
    superseded: int = 0
    due: list[Due] = field(default_factory=list)


def sync(session: Session, today: date, cfg: RuleConfig = RuleConfig()) -> SyncResult:
    """Create reminders for every rule that applies today; close ones that no longer do."""
    result = SyncResult()
    session.flush()
    by_app: dict[int, list[Ev]] = {app_id: [] for app_id in session.scalars(select(Application.id))}
    rows = session.execute(
        select(Event.application_id, Event.id, Event.event_type, Event.event_date, Event.notes)
    ).all()
    for app_id, eid, etype, edate, notes in rows:  # queried fresh, not a cached relationship
        by_app.setdefault(app_id, []).append(Ev(eid, etype, edate, notes))
    for app_id, events in by_app.items():
        result.due += evaluate(app_id, events, today, cfg)
    existing = {
        (r.application_id, r.rule_triggered, r.trigger_key): r
        for r in session.scalars(select(Reminder)).all()
    }
    wanted = set()
    for d in result.due:
        k = (d.application_id, d.rule, d.trigger_key)
        wanted.add(k)
        r = existing.get(k)
        if r is None:
            session.add(Reminder(application_id=d.application_id, rule_triggered=d.rule,
                                 trigger_key=d.trigger_key, due_date=d.due_date,
                                 detail=d.detail, status="pending"))  # fmt: skip
            result.created += 1
        elif r.status != "done" and r.detail != d.detail:
            r.detail = d.detail
            result.updated += 1
    for k, r in existing.items():
        if r.status != "done" and k not in wanted:
            r.status, r.resolution, r.resolved_at = "done", "superseded", datetime.now(SGT)
            result.superseded += 1
    session.flush()
    return result


def select_due(session: Session, today: date, cfg: RuleConfig = RuleConfig()) -> list[Reminder]:
    """Open reminders to show today: not snoozed, and not shown in the last repeat_days
    (interview prep is shown every day it applies)."""
    rows = session.scalars(
        select(Reminder)
        .options(selectinload(Reminder.application))
        .where(Reminder.status != "done")
    ).all()
    out = [
        r
        for r in rows
        if (r.snoozed_until is None or r.snoozed_until <= today)
        and (
            r.last_sent_on is None
            or r.rule_triggered == "interview_prep"
            or (today - r.last_sent_on).days >= cfg.repeat_days
        )
    ]
    return sorted(out, key=lambda r: (RULE_ORDER.get(r.rule_triggered, 9), r.due_date, r.id))


MAX_IN_DIGEST = 10


def digest_blocks(reminders: list[Reminder], limit: int = MAX_IN_DIGEST) -> list[str]:
    blocks = [render(r) for r in reminders[:limit]]
    if len(reminders) > limit:
        blocks.append(f"<i>+{len(reminders) - limit} more: /reminders</i>")
    return blocks


def mark_sent(reminders: list[Reminder], today: date) -> None:
    for r in reminders:
        r.status, r.last_sent_on = "sent", today


def commands(r: Reminder) -> str:
    if r.rule_triggered == "ghost":
        return f"/ghost_{r.id}   /done_{r.id} (keep open)   /snooze_{r.id}"
    if r.rule_triggered == "interview_prep":
        return f"/done_{r.id}"
    return f"/done_{r.id} (followed up)   /snooze_{r.id}"


def render(r: Reminder) -> str:
    """HTML block for the Telegram digest."""
    a = r.application
    title = html.escape(a.company)
    if a.job_url:
        title = f'<a href="{html.escape(a.job_url)}">{title}</a>'
    role = html.escape(a.role if len(a.role) <= 70 else a.role[:67] + "...")
    return (
        f"<b>{title}</b> · {role} <i>(#{a.id})</i>\n"
        f"{html.escape(r.detail or r.rule_triggered)}\n{commands(r)}"
    )
