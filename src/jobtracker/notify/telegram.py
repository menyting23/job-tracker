"""Telegram Bot API notifications."""

from __future__ import annotations

import html

import httpx

API = "https://api.telegram.org/bot{token}/{method}"
MAX_LEN = 4000  # Telegram hard limit is 4096


def _esc(s: str | None) -> str:
    return html.escape(s or "", quote=False)


def format_digest(
    postings: list, run_note: str | None = None, reminders: list[str] | None = None
) -> list[str]:
    """Render follow-up reminders (pre-rendered HTML blocks) and postings into one or
    more HTML messages under the size limit."""
    reminders = reminders or []
    if not postings and not reminders:
        return []
    blocks: list[str] = []
    if reminders:
        n = sum(1 for b in reminders if "/done_" in b)
        blocks.append(f"<b>Follow-ups due ({n})</b>")
        blocks += reminders
    if not postings:
        return _pack(blocks)
    header = (
        f"<b>{len(postings)} new job match{'es' if len(postings) != 1 else ''}</b>\n"
        "<i>Tap /apply_N or /dismiss_N. /help for all commands.</i>"
    )
    if run_note:
        header += f"\n<i>{_esc(run_note)}</i>"
    blocks.append(header)
    for i, p in enumerate(postings, 1):
        title = f'<a href="{_esc(p.url)}">{_esc(p.title)}</a>' if p.url else _esc(p.title)
        lines = [
            f"<b>{i}. {title}</b>",
            f"{_esc(p.company)} · {_esc(p.location or 'n/a')}",
            f"Score {p.score:.0f}/100" + (f" · {_esc(p.matched_role)}" if p.matched_role else ""),
        ]
        if p.score_reason:
            lines.append(f"<i>{_esc(p.score_reason)}</i>")
        lines.append(f"/apply_{p.id}   /dismiss_{p.id}")
        blocks.append("\n".join(lines))
    return _pack(blocks)


def _pack(blocks: list[str]) -> list[str]:
    messages, current = [], blocks[0]
    for block in blocks[1:]:
        if len(current) + len(block) + 2 > MAX_LEN:
            messages.append(current)
            current = block
        else:
            current = f"{current}\n\n{block}"
    messages.append(current)
    return messages


def send_message(token: str, chat_id: str, text: str, client: httpx.Client | None = None) -> None:
    own = client is None
    client = client or httpx.Client(timeout=30)
    try:
        resp = client.post(
            API.format(token=token, method="sendMessage"),
            json={
                "chat_id": chat_id,
                "text": text,
                "parse_mode": "HTML",
                "disable_web_page_preview": True,
            },
        )
        if resp.status_code != 200 or not resp.json().get("ok"):
            raise RuntimeError(f"Telegram sendMessage failed: {resp.status_code} {resp.text[:200]}")
    finally:
        if own:
            client.close()


def get_chat_ids(token: str) -> list[dict]:
    resp = httpx.get(API.format(token=token, method="getUpdates"), timeout=30)
    resp.raise_for_status()
    seen = {}
    for upd in resp.json().get("result", []):
        msg = upd.get("message") or upd.get("channel_post") or {}
        chat = msg.get("chat")
        if chat:
            seen[chat["id"]] = {
                "chat_id": chat["id"],
                "name": chat.get("username") or chat.get("first_name") or chat.get("title"),
                "type": chat.get("type"),
            }
    return list(seen.values())
