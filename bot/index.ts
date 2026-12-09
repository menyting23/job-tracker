/**
 * Telegram webhook for instant bot commands (/apply_123, /event 12 interview, ...).
 *
 * Runs as a Neon Function next to the database. Command logic lives in Postgres
 * (`jt_bot_handle`, migration 0004) and is shared with the Python daily backup
 * (`jt telegram-sync`), so both paths behave identically and never double-handle
 * an update.
 *
 * The DB change and the Telegram reply commit together: on any failure the
 * transaction rolls back and we return 500, so Telegram retries the update (and
 * the 09:00 backup picks it up if retries keep failing).
 */
import { attachDatabasePool } from "@neon/functions";
import { timingSafeEqual } from "node:crypto";
import { Pool } from "pg";

const pool = new Pool({ connectionString: process.env.DATABASE_URL, max: 3 });
attachDatabasePool(pool);

const TOKEN = process.env.TELEGRAM_BOT_TOKEN ?? "";
const CHAT_ID = process.env.TELEGRAM_CHAT_ID ?? "";
const SECRET = process.env.TELEGRAM_WEBHOOK_SECRET ?? "";

interface TelegramUpdate {
  update_id: number;
  message?: { chat?: { id?: number }; text?: string };
}

function sameSecret(given: string | null): boolean {
  const a = Buffer.from(given ?? "");
  const b = Buffer.from(SECRET);
  return SECRET.length > 0 && a.length === b.length && timingSafeEqual(a, b);
}

async function sendMessage(chatId: number, text: string): Promise<void> {
  const res = await fetch(`https://api.telegram.org/bot${TOKEN}/sendMessage`, {
    method: "POST",
    headers: { "content-type": "application/json" },
    body: JSON.stringify({
      chat_id: chatId,
      text,
      parse_mode: "HTML",
      disable_web_page_preview: true,
    }),
  });
  const body = (await res.json().catch(() => ({}))) as { ok?: boolean; description?: string };
  if (!res.ok || !body.ok) {
    throw new Error(`sendMessage failed: ${res.status} ${body.description ?? ""}`);
  }
}

async function handle(update: TelegramUpdate): Promise<Response> {
  const msg = update.message;
  const chatId = msg?.chat?.id;
  if (!msg?.text || chatId === undefined) return new Response("ignored");
  if (String(chatId) !== CHAT_ID) return new Response("ignored"); // private bot

  const client = await pool.connect();
  try {
    await client.query("BEGIN");
    const { rows } = await client.query<{ reply: string | null }>(
      "SELECT jt_bot_handle($1, $2, $3, 'webhook') AS reply",
      [update.update_id, chatId, msg.text],
    );
    const reply = rows[0]?.reply ?? null;
    if (reply !== null) await sendMessage(chatId, reply); // null = already handled
    await client.query("COMMIT");
    return new Response("ok");
  } catch (err) {
    await client.query("ROLLBACK").catch(() => {});
    console.error("update", update.update_id, "failed:", err);
    return new Response("error", { status: 500 }); // Telegram will retry
  } finally {
    client.release();
  }
}

export default {
  async fetch(request: Request): Promise<Response> {
    const { pathname } = new URL(request.url);
    if (request.method === "GET" && pathname === "/health") {
      return new Response(TOKEN && CHAT_ID && SECRET ? "ok" : "misconfigured", {
        status: TOKEN && CHAT_ID && SECRET ? 200 : 500,
      });
    }
    if (request.method !== "POST" || pathname !== "/telegram") {
      return new Response("not found", { status: 404 });
    }
    if (!sameSecret(request.headers.get("x-telegram-bot-api-secret-token"))) {
      return new Response("unauthorized", { status: 401 });
    }
    let update: TelegramUpdate;
    try {
      update = (await request.json()) as TelegramUpdate;
    } catch {
      return new Response("bad request", { status: 400 });
    }
    if (typeof update?.update_id !== "number") return new Response("ignored");
    return handle(update);
  },
};
