"""Phase 4: follow-up reminders.

Extends the `reminders` table (0001) so the rule engine can dedupe, repeat and
snooze reminders, and adds Telegram commands /done_N, /snooze_N, /ghost_N and
/reminders as Postgres functions (shared by the webhook and the daily backup).

Revision ID: 0005
Revises: 0004
"""

import importlib.util
from pathlib import Path

import sqlalchemy as sa
from alembic import op

revision = "0005"
down_revision = "0004"
branch_labels = None
depends_on = None

FUNCTIONS = r"""
CREATE OR REPLACE FUNCTION jt_rule_label(p_rule text) RETURNS text
LANGUAGE sql IMMUTABLE AS $$
  SELECT CASE p_rule
    WHEN 'follow_up' THEN 'send a polite follow-up'
    WHEN 'check_in' THEN 'check in with the recruiter'
    WHEN 'thank_you' THEN 'send a thank-you / nudge'
    WHEN 'ghost' THEN 'mark as ghosted?'
    WHEN 'interview_prep' THEN 'prepare for the interview'
    ELSE p_rule END
$$;

CREATE OR REPLACE FUNCTION jt_reminder_done(p_id int, p_today date) RETURNS text
LANGUAGE plpgsql AS $$
DECLARE
  r reminders%ROWTYPE;
  a applications%ROWTYPE;
BEGIN
  SELECT * INTO r FROM reminders WHERE id = p_id FOR UPDATE;
  IF NOT FOUND THEN
    RETURN format('Reminder #%s not found. /reminders lists open ones.', p_id);
  END IF;
  SELECT * INTO a FROM applications WHERE id = r.application_id;
  IF r.status = 'done' THEN
    RETURN format('Reminder #%s is already closed.', p_id);
  END IF;
  IF r.rule_triggered IN ('follow_up', 'check_in', 'thank_you') THEN
    INSERT INTO events (application_id, event_type, event_date, notes)
    VALUES (a.id, 'followup_sent', p_today, 'via reminder ' || r.rule_triggered);
    UPDATE reminders SET status = 'done', resolution = 'followed_up', resolved_at = now()
     WHERE id = p_id;
    RETURN format('Logged a follow-up for #%s %s. Reminder cleared.', a.id, jt_esc(a.company));
  ELSIF r.rule_triggered = 'ghost' THEN
    UPDATE reminders SET status = 'done', resolution = 'kept_open', resolved_at = now()
     WHERE id = p_id;
    RETURN format('Keeping #%s %s open; I won''t ask again until its stage changes.',
                  a.id, jt_esc(a.company));
  ELSE
    UPDATE reminders SET status = 'done', resolution = 'done', resolved_at = now()
     WHERE id = p_id;
    RETURN format('Done: #%s %s. Good luck!', a.id, jt_esc(a.company));
  END IF;
END $$;

CREATE OR REPLACE FUNCTION jt_reminder_snooze(p_id int, p_today date, p_days int DEFAULT 3)
RETURNS text LANGUAGE plpgsql AS $$
DECLARE
  r reminders%ROWTYPE;
BEGIN
  SELECT * INTO r FROM reminders WHERE id = p_id FOR UPDATE;
  IF NOT FOUND THEN
    RETURN format('Reminder #%s not found.', p_id);
  END IF;
  IF r.status = 'done' THEN
    RETURN format('Reminder #%s is already closed.', p_id);
  END IF;
  UPDATE reminders SET snoozed_until = p_today + p_days WHERE id = p_id;
  RETURN format('Snoozed reminder #%s until %s.', p_id, to_char(p_today + p_days, 'DD Mon'));
END $$;

CREATE OR REPLACE FUNCTION jt_reminder_ghost(p_id int, p_today date) RETURNS text
LANGUAGE plpgsql AS $$
DECLARE
  r reminders%ROWTYPE;
  a applications%ROWTYPE;
BEGIN
  SELECT * INTO r FROM reminders WHERE id = p_id FOR UPDATE;
  IF NOT FOUND THEN
    RETURN format('Reminder #%s not found.', p_id);
  END IF;
  SELECT * INTO a FROM applications WHERE id = r.application_id;
  IF a.current_stage IN ('rejected', 'withdrawn', 'ghosted') THEN
    UPDATE reminders SET status = 'done', resolution = 'superseded', resolved_at = now()
     WHERE application_id = a.id AND status <> 'done';
    RETURN format('#%s %s is already closed (%s).', a.id, jt_esc(a.company), a.current_stage);
  END IF;
  INSERT INTO events (application_id, event_type, event_date, notes)
  VALUES (a.id, 'ghosted', p_today, 'via reminder');
  PERFORM jt_refresh_stage(a.id);
  UPDATE reminders
     SET status = 'done',
         resolution = CASE WHEN id = p_id THEN 'ghosted' ELSE 'superseded' END,
         resolved_at = now()
   WHERE application_id = a.id AND status <> 'done';
  RETURN format('Marked #%s %s as ghosted. Onwards!', a.id, jt_esc(a.company));
END $$;

CREATE OR REPLACE FUNCTION jt_bot_reminders(p_today date) RETURNS text
LANGUAGE sql STABLE AS $$
  SELECT coalesce(
    E'<b>Open follow-ups</b>\n\n' || string_agg(
      format(E'<b>%s</b> · %s\n%s\n%s',
             jt_esc(a.company), jt_esc(left(a.role, 60)),
             jt_esc(coalesce(r.detail, jt_rule_label(r.rule_triggered))),
             CASE r.rule_triggered
               WHEN 'ghost' THEN format('/ghost_%s   /done_%s (keep open)   /snooze_%s',
                                        r.id, r.id, r.id)
               WHEN 'interview_prep' THEN format('/done_%s', r.id)
               ELSE format('/done_%s (followed up)   /snooze_%s', r.id, r.id) END)
      || CASE WHEN r.snoozed_until > p_today
              THEN format(' <i>(snoozed to %s)</i>', to_char(r.snoozed_until, 'DD Mon'))
              ELSE '' END,
      E'\n\n' ORDER BY r.due_date, r.id),
    'No follow-ups due. Nice.')
  FROM reminders r JOIN applications a ON a.id = r.application_id
  WHERE r.status <> 'done'
$$;

CREATE OR REPLACE FUNCTION jt_bot_help() RETURNS text
LANGUAGE sql IMMUTABLE AS $$
  SELECT E'<b>job-tracker bot</b>\n'
      || E'/matches - top open job matches\n'
      || E'/apply_123 - log an application for posting 123\n'
      || E'/dismiss_123 - hide posting 123\n'
      || E'/list - your active applications\n'
      || E'/event 12 interview [YYYY-MM-DD] [notes] - log a stage change for application 12\n'
      || E'    types: screen, oa, interview, offer, rejected, ghosted, withdrawn, followup\n'
      || E'    a future-dated interview gets a prep reminder the day before\n'
      || E'/add Company | Role | source - log an application you found yourself\n'
      || E'    sources: referral, linkedin, careers_page, job_board, recruiter, other\n'
      || E'/reminders - open follow-ups\n'
      || E'/done_5 - I followed up (or: keep open / prepped)\n'
      || E'/snooze_5 - remind me again in 3 days\n'
      || E'/ghost_5 - close the application as ghosted'
$$;

CREATE OR REPLACE FUNCTION jt_bot_command(p_text text, p_today date) RETURNS text
LANGUAGE plpgsql AS $$
DECLARE
  m text[];
  v_cmd text;
  v_args text;
  v_id text;
BEGIN
  m := regexp_match(btrim(coalesce(p_text, '')), '^/([A-Za-z]+)(?:_(\d+))?(?:@\w+)?\s*(.*)$');
  IF m IS NULL THEN
    RETURN E'I only understand commands.\n\n' || jt_bot_help();
  END IF;
  v_cmd := lower(m[1]);
  v_args := btrim(coalesce(m[2], '') || ' ' || coalesce(m[3], ''));
  v_id := substring(v_args from '^(\d+)');
  CASE v_cmd
    WHEN 'start', 'help' THEN
      RETURN jt_bot_help();
    WHEN 'apply' THEN
      IF v_id IS NULL THEN RETURN 'Usage: /apply_123 (posting id from the digest or /matches)'; END IF;
      RETURN jt_bot_apply(v_id::int, p_today);
    WHEN 'dismiss' THEN
      IF v_id IS NULL THEN RETURN 'Usage: /dismiss_123'; END IF;
      RETURN jt_bot_dismiss(v_id::int);
    WHEN 'event', 'e' THEN
      RETURN jt_bot_event(v_args, p_today);
    WHEN 'add' THEN
      RETURN jt_bot_add(v_args, p_today);
    WHEN 'list' THEN
      RETURN jt_bot_list();
    WHEN 'matches' THEN
      RETURN jt_bot_matches();
    WHEN 'reminders', 'followups' THEN
      RETURN jt_bot_reminders(p_today);
    WHEN 'done' THEN
      IF v_id IS NULL THEN RETURN 'Usage: /done_5 (reminder id from the digest or /reminders)'; END IF;
      RETURN jt_reminder_done(v_id::int, p_today);
    WHEN 'snooze' THEN
      IF v_id IS NULL THEN RETURN 'Usage: /snooze_5'; END IF;
      RETURN jt_reminder_snooze(v_id::int, p_today, 3);
    WHEN 'ghost' THEN
      IF v_id IS NULL THEN RETURN 'Usage: /ghost_5'; END IF;
      RETURN jt_reminder_ghost(v_id::int, p_today);
    ELSE
      RETURN format(E'Unknown command /%s.\n\n', jt_esc(v_cmd)) || jt_bot_help();
  END CASE;
END $$;
"""

DROPS = """
DROP FUNCTION IF EXISTS jt_bot_reminders(date);
DROP FUNCTION IF EXISTS jt_reminder_ghost(int, date);
DROP FUNCTION IF EXISTS jt_reminder_snooze(int, date, int);
DROP FUNCTION IF EXISTS jt_reminder_done(int, date);
DROP FUNCTION IF EXISTS jt_rule_label(text);
"""


def _raw(sql: str) -> None:
    # Raw DBAPI cursor: the SQL contains ':' and '%' that SQLAlchemy would bind.
    cur = op.get_bind().connection.cursor()
    try:
        cur.execute(sql)
    finally:
        cur.close()


def upgrade() -> None:
    op.add_column(
        "reminders", sa.Column("trigger_key", sa.String(50), nullable=False, server_default="")
    )
    op.add_column("reminders", sa.Column("detail", sa.Text))
    op.add_column(
        "reminders",
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
    )
    op.add_column("reminders", sa.Column("last_sent_on", sa.Date))
    op.add_column("reminders", sa.Column("snoozed_until", sa.Date))
    op.add_column("reminders", sa.Column("resolution", sa.String(20)))
    op.add_column("reminders", sa.Column("resolved_at", sa.DateTime(timezone=True)))
    op.create_unique_constraint(
        "uq_reminders_app_rule_key",
        "reminders",
        ["application_id", "rule_triggered", "trigger_key"],
    )
    op.create_index("ix_reminders_status", "reminders", ["status"])
    _raw(FUNCTIONS)


def downgrade() -> None:
    _raw(DROPS)
    # Restore the 0004 versions of jt_bot_help / jt_bot_command.
    spec = importlib.util.spec_from_file_location(
        "m0004", Path(__file__).with_name("0004_telegram_bot.py")
    )
    m0004 = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m0004)
    _raw(m0004.FUNCTIONS)
    op.drop_index("ix_reminders_status", table_name="reminders")
    op.drop_constraint("uq_reminders_app_rule_key", "reminders", type_="unique")
    for col in ("resolved_at", "resolution", "snoozed_until", "last_sent_on", "created_at",
                "detail", "trigger_key"):  # fmt: skip
        op.drop_column("reminders", col)
