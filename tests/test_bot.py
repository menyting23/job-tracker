from datetime import date

import httpx
import pytest
from sqlalchemy import text

from jobtracker import bot
from jobtracker.config import Settings
from jobtracker.models import Application, Event, JobPosting
from jobtracker.stages import derive_current_stage

TODAY = date(2026, 12, 9)


def cmd(session, body: str) -> str:
    return session.execute(text("SELECT jt_bot_command(:t, :d)"), {"t": body, "d": TODAY}).scalar()


@pytest.fixture
def posting(session):
    p = JobPosting(
        source="greenhouse",
        external_id="b1",
        company="Acme <AI>",
        title="ML Engineer",
        location="Singapore",
        url="https://x.example/1",
        score=81.4,
        status="notified",
    )
    session.add(p)
    session.flush()
    return p


def test_help_and_unknown(session):
    assert "/matches" in cmd(session, "/start")
    assert "Unknown command /foo" in cmd(session, "/foo")
    assert "only understand commands" in cmd(session, "hi there")


def test_apply_tappable_and_spaced_forms(session, posting):
    reply = cmd(session, f"/apply_{posting.id}")
    assert "Logged application" in reply and "Acme &lt;AI&gt;" in reply  # escaped
    session.expire_all()
    app = session.query(Application).filter_by(posting_id=posting.id).one()
    assert (app.source, app.current_stage, app.applied_date) == ("discovered", "applied", TODAY)
    assert session.get(JobPosting, posting.id).status == "applied"
    assert "Already applied" in cmd(session, f"/apply {posting.id}")
    assert "/apply@findyouajob_bot" and "Already applied" in cmd(
        session, f"/apply@findyouajob_bot {posting.id}"
    )


def test_apply_detects_existing_application_by_url(session, posting):
    session.add(
        Application(
            company="Acme",
            role="Other",
            source="linkedin",
            job_url=posting.url,
            applied_date=date(2026, 12, 1),
        )
    )
    session.flush()
    assert "Already logged as application" in cmd(session, f"/apply_{posting.id}")


def test_apply_and_dismiss_errors(session, posting):
    assert "not found" in cmd(session, "/apply_99999999")
    assert "Usage" in cmd(session, "/apply")
    assert "Dismissed" in cmd(session, f"/dismiss_{posting.id}")
    session.expire_all()
    assert session.get(JobPosting, posting.id).status == "dismissed"


def test_event_aliases_dates_and_stage_matches_python(session, posting):
    cmd(session, f"/apply_{posting.id}")
    app = session.query(Application).filter_by(posting_id=posting.id).one()
    r = cmd(session, f"/event {app.id} interview 2026-12-20 panel")
    assert "interview on 2026-12-20" in r and "Stage now: <b>interview</b>" in r
    # logged out of order: an earlier screen must not change the stage
    r = cmd(session, f"/event {app.id} screen yesterday")
    assert "recruiter_screen on 2026-12-08" in r and "<b>interview</b>" in r
    cmd(session, f"/event {app.id} followup")
    session.expire_all()
    rows = (
        session.query(Event.event_type, Event.event_date, Event.id)
        .filter_by(application_id=app.id)
        .all()
    )
    assert session.get(Application, app.id).current_stage == derive_current_stage(rows)
    assert "Unknown event" in cmd(session, f"/event {app.id} dance")
    assert "Invalid date" in cmd(session, f"/event {app.id} offer 2026-13-45")
    assert "not found" in cmd(session, "/event 99999999 offer")
    assert "Usage" in cmd(session, "/event")


def test_add_list_and_matches(session, posting):
    assert "Logged application" in cmd(session, "/add Foo Labs | Data Analyst | referral")
    assert "Already logged today" in cmd(session, "/add foo labs | data analyst")
    assert "Unknown source" in cmd(session, "/add A | B | myspace")
    assert "Usage" in cmd(session, "/add OnlyCompany")
    assert "Foo Labs / Data Analyst [applied]" in cmd(session, "/list")
    m = cmd(session, "/matches")
    assert f"/apply_{posting.id}" in m and "<b>81</b>" in m


def test_handle_is_idempotent(session):
    first = session.execute(text("SELECT jt_bot_handle(-5, 1, '/help', 'test')")).scalar()
    again = session.execute(text("SELECT jt_bot_handle(-5, 1, '/help', 'test')")).scalar()
    assert first and again is None


# ---------------------------------------------------------------- backup sync


class FakeTelegram:
    def __init__(
        self, webhook_url="https://hook.example/telegram", pending=0, updates=(), fail_send=False
    ):
        self.webhook_url, self.pending = webhook_url, pending
        self.queue = list(updates)
        self.sent, self.calls, self.fail_send = [], [], fail_send

    def __call__(self, request: httpx.Request) -> httpx.Response:
        import json

        method = request.url.path.rsplit("/", 1)[-1]
        body = json.loads(request.content or b"{}")
        self.calls.append(method)
        if method == "getWebhookInfo":
            return self._ok(
                {
                    "url": self.webhook_url or "",
                    "pending_update_count": self.pending,
                    "last_error_message": "Connection timed out" if self.pending else None,
                }
            )
        if method == "deleteWebhook":
            self.webhook_url = None
            return self._ok(True)
        if method == "setWebhook":
            self.webhook_url = body["url"]
            return self._ok(True)
        if method == "getUpdates":
            if self.webhook_url:
                return httpx.Response(409, json={"ok": False, "description": "Conflict"})
            if "offset" in body:
                self.queue = [u for u in self.queue if u["update_id"] >= body["offset"]]
            return self._ok(self.queue[:100])
        if method == "sendMessage":
            if self.fail_send:
                return httpx.Response(500, json={"ok": False, "description": "boom"})
            self.sent.append(body["text"])
            return self._ok({})
        raise AssertionError(method)

    @staticmethod
    def _ok(result):
        return httpx.Response(200, json={"ok": True, "result": result})


def _settings():
    return Settings(
        _env_file=None,
        telegram_bot_token="t",
        telegram_chat_id="42",
        telegram_webhook_url="https://hook.example/telegram",
        telegram_webhook_secret="s3cret",
    )


def _msg(update_id, body, chat=42):
    return {"update_id": update_id, "message": {"chat": {"id": chat}, "text": body}}


def test_sync_noop_when_webhook_healthy(session):
    fake = FakeTelegram(pending=0)
    r = bot.sync(session, _settings(), httpx.Client(transport=httpx.MockTransport(fake)))
    assert r.mode == "none" and fake.calls == ["getWebhookInfo"]


def test_sync_drains_missed_messages_and_restores_webhook(session, posting):
    updates = [
        _msg(-101, f"/apply_{posting.id}"),
        _msg(-102, "/list"),
        _msg(-103, "/help", chat=999),
    ]  # stranger is ignored
    fake = FakeTelegram(pending=3, updates=updates)
    r = bot.sync(session, _settings(), httpx.Client(transport=httpx.MockTransport(fake)))
    assert (r.mode, r.handled, r.ignored, r.restored) == ("drained", 2, 1, True)
    assert fake.webhook_url == "https://hook.example/telegram"
    assert "Logged application" in fake.sent[0] and "Active applications" in fake.sent[1]
    assert fake.queue == []  # confirmed via offset
    # the webhook delivering the same updates later must not double-apply
    assert bot.process_update(session, updates[0], _settings(), None) == "duplicate"


def test_sync_send_failure_keeps_update_queued(session, posting):
    fake = FakeTelegram(pending=1, updates=[_msg(-201, f"/dismiss_{posting.id}")], fail_send=True)
    r = bot.sync(session, _settings(), httpx.Client(transport=httpx.MockTransport(fake)))
    assert r.handled == 0 and r.errors and r.restored
    session.expire_all()
    assert session.get(JobPosting, posting.id).status == "notified"  # rolled back
    assert len(fake.queue) == 1  # not confirmed, Telegram will redeliver


def test_sync_polls_when_no_webhook(session):
    s = _settings()
    s.telegram_webhook_url = None
    fake = FakeTelegram(webhook_url=None, updates=[_msg(-301, "/help")])
    r = bot.sync(session, s, httpx.Client(transport=httpx.MockTransport(fake)))
    assert r.mode == "polled" and r.handled == 1 and not r.restored
