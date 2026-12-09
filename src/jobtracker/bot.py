"""Telegram bot commands (/apply_123, /event 12 interview, ...).

Instant path: Telegram -> webhook on a Neon Function (bot/index.ts).
Backup path:  the daily 09:00 run calls `sync()`. If Telegram reports messages the
webhook did not deliver, it temporarily removes the webhook, drains the queue with
getUpdates, then restores the webhook.

Both paths call the same Postgres function `jt_bot_handle` (migration 0004), which
records each update_id once, so a message is never handled twice.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field

import httpx
from sqlalchemy import text
from sqlalchemy.orm import Session

from jobtracker.config import Settings

log = logging.getLogger(__name__)
API = "https://api.telegram.org/bot{token}/{method}"
ALLOWED_UPDATES = ["message"]


class TelegramError(RuntimeError):
    pass


def api(token: str, method: str, client: httpx.Client, **params):
    resp = client.post(API.format(token=token, method=method), json=params, timeout=30)
    try:
        data = resp.json()
    except ValueError as exc:
        raise TelegramError(f"{method}: HTTP {resp.status_code}") from exc
    if not data.get("ok"):
        raise TelegramError(f"{method}: {data.get('description') or resp.status_code}")
    return data["result"]


def handle_command(session: Session, update_id: int, chat_id: int, body: str, via: str):
    """Run the shared SQL handler. Returns the reply, or None if already handled."""
    return session.execute(
        text("SELECT jt_bot_handle(:u, :c, :t, :v)"),
        {"u": update_id, "c": chat_id, "t": body, "v": via},
    ).scalar()


def process_update(
    session: Session, update: dict, settings: Settings, client: httpx.Client, via: str = "backup"
) -> str:
    """Handle one update. Returns 'handled', 'duplicate' or 'ignored'.

    The DB change and the reply succeed together: if sending fails, the
    transaction is rolled back and the update stays unhandled.
    """
    msg = update.get("message") or {}
    body = msg.get("text")
    chat_id = (msg.get("chat") or {}).get("id")
    if not body or chat_id is None:
        return "ignored"
    if str(chat_id) != str(settings.telegram_chat_id):
        log.warning("ignoring message from unknown chat %s", chat_id)
        return "ignored"
    nested = session.begin_nested()
    try:
        reply = handle_command(session, update["update_id"], chat_id, body, via)
        if reply is not None:
            api(
                settings.telegram_bot_token,
                "sendMessage",
                client,
                chat_id=chat_id,
                text=reply,
                parse_mode="HTML",
                disable_web_page_preview=True,
            )
        nested.commit()
        session.commit()
    except Exception:
        nested.rollback()
        raise
    return "handled" if reply is not None else "duplicate"


# ---------------------------------------------------------------- webhook management


def set_webhook(settings: Settings, client: httpx.Client) -> None:
    if not (settings.telegram_webhook_url and settings.telegram_webhook_secret):
        raise TelegramError("TELEGRAM_WEBHOOK_URL / TELEGRAM_WEBHOOK_SECRET not set")
    api(
        settings.telegram_bot_token,
        "setWebhook",
        client,
        url=settings.telegram_webhook_url,
        secret_token=settings.telegram_webhook_secret,
        allowed_updates=ALLOWED_UPDATES,
        drop_pending_updates=False,
        max_connections=5,
    )


def webhook_info(settings: Settings, client: httpx.Client) -> dict:
    return api(settings.telegram_bot_token, "getWebhookInfo", client)


@dataclass
class SyncReport:
    webhook_url: str | None = None
    pending: int = 0
    webhook_error: str | None = None
    mode: str = "none"  # none | drained | polled
    handled: int = 0
    duplicates: int = 0
    ignored: int = 0
    restored: bool = False
    errors: list[str] = field(default_factory=list)

    def summary(self) -> str:
        return (
            f"mode={self.mode} pending={self.pending} handled={self.handled} "
            f"duplicates={self.duplicates} ignored={self.ignored} "
            f"webhook_restored={self.restored}"
            + (f" last_webhook_error={self.webhook_error!r}" if self.webhook_error else "")
        )


def sync(session: Session, settings: Settings, client: httpx.Client | None = None) -> SyncReport:
    """Daily backup: handle any messages the instant webhook missed."""
    if not settings.telegram_bot_token:
        raise TelegramError("TELEGRAM_BOT_TOKEN not set")
    own = client is None
    client = client or httpx.Client(timeout=30)
    report = SyncReport()
    try:
        info = webhook_info(settings, client)
        report.webhook_url = info.get("url") or None
        report.pending = int(info.get("pending_update_count") or 0)
        report.webhook_error = info.get("last_error_message")
        configured = settings.telegram_webhook_url
        if report.webhook_url and report.pending == 0:
            if configured and report.webhook_url != configured:
                set_webhook(settings, client)  # self-heal a changed URL
                report.restored = True
            return report  # webhook is healthy; nothing was missed
        if report.webhook_url:
            # getUpdates is refused while a webhook is set; pending updates are kept.
            api(settings.telegram_bot_token, "deleteWebhook", client, drop_pending_updates=False)
            report.mode = "drained"
        else:
            report.mode = "polled"
        try:
            _drain(session, settings, client, report)
        except Exception as exc:  # leave the rest queued for the webhook to retry
            report.errors.append(str(exc))
        finally:
            if configured and settings.telegram_webhook_secret:
                try:
                    set_webhook(settings, client)
                    report.restored = True
                except Exception as exc:
                    report.errors.append(f"restoring webhook failed: {exc}")
        return report
    finally:
        if own:
            client.close()


def _drain(session: Session, settings: Settings, client: httpx.Client, report: SyncReport):
    offset = None
    for _ in range(50):  # at most 50 batches of 100 updates
        params = {"timeout": 0, "allowed_updates": ALLOWED_UPDATES}
        if offset is not None:
            params["offset"] = offset  # also confirms everything before it
        updates = api(settings.telegram_bot_token, "getUpdates", client, **params)
        if not updates:
            return
        for u in updates:
            status = process_update(session, u, settings, client, via="backup")
            field_name = {"handled": "handled", "duplicate": "duplicates", "ignored": "ignored"}
            setattr(report, field_name[status], getattr(report, field_name[status]) + 1)
            offset = u["update_id"] + 1
