from datetime import date, timedelta

import pytest
from sqlalchemy import text

from jobtracker import reminders as rem
from jobtracker.models import Application, Event, Reminder
from jobtracker.notify import telegram
from jobtracker.services import ingest

TODAY = date(2026, 12, 16)
D = lambda n: TODAY - timedelta(days=n)  # noqa: E731


def ev(*items):
    return [rem.Ev(i, t, d, n) for i, (t, d, *rest) in enumerate(items, 1) for n in [rest[0]
            if rest else None]]  # fmt: skip


def rules(events, today=TODAY):
    return [d.rule for d in rem.evaluate(1, events, today)]


# ---------------------------------------------------------------- pure rules (fixed today)


@pytest.mark.parametrize(
    ("events", "expected"),
    [
        (ev(("applied", D(7))), ["follow_up"]),
        (ev(("applied", D(6))), []),
        (ev(("applied", D(10)), ("followup_sent", D(2))), []),  # follow-up resets the clock
        (ev(("applied", D(20)), ("followup_sent", D(8))), ["follow_up"]),
        (ev(("applied", D(10)), ("recruiter_screen", D(5))), ["check_in"]),
        (ev(("applied", D(10)), ("assessment", D(4))), []),
        (ev(("applied", D(10)), ("interview", D(3))), ["thank_you"]),
        (ev(("applied", D(10)), ("interview", D(2))), []),
        (ev(("applied", D(30))), ["ghost"]),  # ghost replaces follow-up
        (ev(("applied", D(40)), ("rejected", D(35))), []),
        (ev(("applied", D(40)), ("offer", D(31))), []),
        (ev(("saved", D(20))), []),
        ([], []),
        # logged out of order: the screen dated earlier doesn't hide the interview
        (ev(("applied", D(20)), ("interview", D(4)), ("recruiter_screen", D(10))), ["thank_you"]),
    ],
)
def test_rules(events, expected):
    assert rules(events) == expected


def test_interview_prep_tomorrow_and_today_suppresses_chasing():
    events = ev(("applied", D(10)), ("interview", TODAY + timedelta(1), "Panel with Ana"))
    due = rem.evaluate(1, events, TODAY)
    assert [d.rule for d in due] == ["interview_prep"]  # no follow-up while one is scheduled
    assert "tomorrow" in due[0].detail and "Panel with Ana" in due[0].detail
    today_due = rem.evaluate(1, events, TODAY + timedelta(1))
    assert today_due[0].rule == "interview_prep" and "today" in today_due[0].detail
    assert rules(events, TODAY + timedelta(4)) == ["thank_you"]
    # an interview next week: nothing yet, and no follow-up either
    assert rules(ev(("applied", D(10)), ("interview", TODAY + timedelta(7)))) == []


def test_thresholds_configurable():
    cfg = rem.RuleConfig(applied_days=3)
    assert [d.rule for d in rem.evaluate(1, ev(("applied", D(3))), TODAY, cfg)] == ["follow_up"]


def test_detail_text():
    [d] = rem.evaluate(1, ev(("applied", D(9))), TODAY)
    assert d.detail == "Applied 9 days ago, no reply. Send a polite follow-up."
    [d] = rem.evaluate(1, ev(("applied", D(20)), ("followup_sent", D(8))), TODAY)
    assert "(last activity 8 days ago)" in d.detail


# ---------------------------------------------------------------- DB


def add_app(session, company, *events):
    a = ingest.quick_add(session, company=company, role="Data Engineer",
                         applied_date=events[0][1] if events else D(9))  # fmt: skip
    for t, d in events[1:]:
        ingest.add_event(session, a.id, t, d)
    return a


def test_sync_creates_dedupes_and_supersedes(session):
    a = add_app(session, "Acme", ("applied", D(8)))
    r1 = rem.sync(session, TODAY)
    assert (r1.created, r1.superseded) == (1, 0)
    assert rem.sync(session, TODAY).created == 0  # idempotent
    [r] = session.query(Reminder).filter_by(application_id=a.id).all()
    assert r.rule_triggered == "follow_up" and r.status == "pending"
    ingest.add_event(session, a.id, "recruiter_screen", D(1))  # recruiter replied
    res = rem.sync(session, TODAY)
    assert res.superseded == 1
    session.refresh(r)
    assert (r.status, r.resolution) == ("done", "superseded")


def test_repeat_every_three_days_and_snooze(session):
    add_app(session, "Acme", ("applied", D(8)))
    rem.sync(session, TODAY)
    due = rem.select_due(session, TODAY)
    assert len(due) == 1
    rem.mark_sent(due, TODAY)
    for n, expected in [(1, 0), (2, 0), (3, 1)]:
        rem.sync(session, TODAY + timedelta(n))
        assert len(rem.select_due(session, TODAY + timedelta(n))) == expected
    r = due[0]
    session.execute(text("SELECT jt_reminder_snooze(:i, :d)"), {"i": r.id, "d": TODAY})
    session.refresh(r)
    assert r.snoozed_until == TODAY + timedelta(3)
    r.last_sent_on = None
    assert rem.select_due(session, TODAY + timedelta(2)) == []
    assert len(rem.select_due(session, TODAY + timedelta(3))) == 1


def cmd(session, body):
    return session.execute(text("SELECT jt_bot_command(:t, :d)"), {"t": body, "d": TODAY}).scalar()


def test_bot_done_logs_followup(session):
    a = add_app(session, "Acme", ("applied", D(8)))
    rem.sync(session, TODAY)
    r = session.query(Reminder).filter_by(application_id=a.id).one()
    reply = cmd(session, f"/done_{r.id}")
    assert "Logged a follow-up" in reply
    session.expire_all()
    assert session.get(Reminder, r.id).resolution == "followed_up"
    types = [e.event_type for e in session.query(Event).filter_by(application_id=a.id)]
    assert types == ["applied", "followup_sent"]
    assert session.get(Application, a.id).current_stage == "applied"
    assert "already closed" in cmd(session, f"/done_{r.id}")
    # the follow-up reset the clock, so the next sync doesn't recreate anything
    assert rem.sync(session, TODAY).created == 0


def test_bot_ghost_closes_application(session):
    a = add_app(session, "Acme", ("applied", D(31)))
    rem.sync(session, TODAY)
    r = session.query(Reminder).filter_by(application_id=a.id).one()
    assert r.rule_triggered == "ghost"
    assert "Marked #" in cmd(session, f"/ghost_{r.id}")
    session.expire_all()
    assert session.get(Application, a.id).current_stage == "ghosted"
    assert rem.sync(session, TODAY).created == 0


def test_bot_keep_open_on_ghost_prompt(session):
    a = add_app(session, "Acme", ("applied", D(31)))
    rem.sync(session, TODAY)
    r = session.query(Reminder).filter_by(application_id=a.id).one()
    assert "Keeping" in cmd(session, f"/done_{r.id}")
    session.expire_all()
    assert session.get(Application, a.id).current_stage == "applied"
    assert rem.sync(session, TODAY).created == 0  # same stage: not asked again


def test_bot_reminders_list_and_errors(session):
    add_app(session, "Acme <Labs>", ("applied", D(8)))
    rem.sync(session, TODAY)
    out = cmd(session, "/reminders")
    assert "Acme &lt;Labs&gt;" in out and "/done_" in out and "/snooze_" in out
    assert "not found" in cmd(session, "/done_99999999")
    assert "Usage" in cmd(session, "/snooze")
    assert "/reminders" in cmd(session, "/help")


def test_digest_with_reminders_only(session, monkeypatch, profile):
    from jobtracker.config import Settings
    from jobtracker.services import discovery

    sent = []
    monkeypatch.setattr(telegram, "send_message", lambda tok, chat, t: sent.append(t))
    add_app(session, "Acme", ("applied", D(8)))
    s = Settings(_env_file=None, telegram_bot_token="t", telegram_chat_id="c", llm_api_key=None)
    report = discovery.run_discovery(session, settings=s, profile=profile, companies={},
                                     raw=[], today=TODAY, extract_skills=False)  # fmt: skip
    assert report.reminders == 1 and len(sent) == 1
    assert "Follow-ups due (1)" in sent[0] and "Acme" in sent[0]
    assert "new job match" not in sent[0] and "LLM rerank" not in sent[0]
    # shown today -> not repeated tomorrow
    sent.clear()
    discovery.run_discovery(session, settings=s, profile=profile, companies={}, raw=[],
                            today=TODAY + timedelta(1), extract_skills=False)  # fmt: skip
    assert sent == []


def test_dry_run_does_not_touch_reminders(session, profile):
    from jobtracker.config import Settings
    from jobtracker.services import discovery

    add_app(session, "Acme", ("applied", D(8)))
    discovery.run_discovery(session, settings=Settings(_env_file=None), profile=profile,
                            companies={}, raw=[], send=False, today=TODAY)  # fmt: skip
    assert session.query(Reminder).count() == 0


def test_digest_caps_reminders():
    blocks = [f"r{i} /done_{i}" for i in range(12)]
    msgs = telegram.format_digest([], None, blocks[:10] + ["<i>+2 more: /reminders</i>"])
    assert "Follow-ups due (10)" in msgs[0] and "+2 more" in msgs[0]
