"""Telegram bot: processed-update log + SQL command handlers.

The command logic lives in Postgres so the instant path (Neon Function webhook,
TypeScript) and the daily backup (Python getUpdates) run exactly the same code.
`jt_bot_handle` records each Telegram update_id once; a repeat returns NULL.

Revision ID: 0004
Revises: 0003
"""

import sqlalchemy as sa
from alembic import op

revision = "0004"
down_revision = "0003"
branch_labels = None
depends_on = None

FUNCTIONS = r"""
CREATE OR REPLACE FUNCTION jt_esc(t text) RETURNS text
LANGUAGE sql IMMUTABLE AS $$
  SELECT replace(replace(replace(replace(coalesce(t, ''), '&', '&amp;'),
         '<', '&lt;'), '>', '&gt;'), '"', '&quot;')
$$;

-- Same rule as jobtracker.stages.derive_current_stage: latest stage event by
-- (date, id) wins; follow-ups are not stages.
CREATE OR REPLACE FUNCTION jt_refresh_stage(p_app int) RETURNS text
LANGUAGE sql AS $$
  UPDATE applications a SET current_stage = (
      SELECT e.event_type FROM events e
      WHERE e.application_id = p_app AND e.event_type <> 'followup_sent'
      ORDER BY e.event_date DESC, e.id DESC LIMIT 1)
  WHERE a.id = p_app
  RETURNING a.current_stage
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
      || E'/add Company | Role | source - log an application you found yourself\n'
      || E'    sources: referral, linkedin, careers_page, job_board, recruiter, other'
$$;

CREATE OR REPLACE FUNCTION jt_bot_apply(p_id int, p_today date) RETURNS text
LANGUAGE plpgsql AS $$
DECLARE
  p job_postings%ROWTYPE;
  v_app int;
BEGIN
  SELECT * INTO p FROM job_postings WHERE id = p_id FOR UPDATE;
  IF NOT FOUND THEN
    RETURN format('Posting #%s not found.', p_id);
  END IF;
  IF p.status = 'applied' THEN
    SELECT id INTO v_app FROM applications WHERE posting_id = p_id ORDER BY id LIMIT 1;
    RETURN format('Already applied to posting #%s (application #%s).', p_id,
                  coalesce(v_app::text, '?'));
  END IF;
  SELECT id INTO v_app FROM applications
   WHERE (p.url IS NOT NULL AND job_url = p.url)
      OR (lower(company) = lower(btrim(p.company)) AND lower(role) = lower(btrim(p.title))
          AND applied_date = p_today)
   ORDER BY id LIMIT 1;
  IF v_app IS NOT NULL THEN
    UPDATE job_postings SET status = 'applied' WHERE id = p_id;
    RETURN format('Already logged as application #%s.', v_app);
  END IF;
  INSERT INTO applications (company, role, source, location, job_url, applied_date, posting_id)
  VALUES (btrim(p.company), btrim(p.title), 'discovered', p.location, p.url, p_today, p_id)
  RETURNING id INTO v_app;
  INSERT INTO events (application_id, event_type, event_date, notes)
  VALUES (v_app, 'applied', p_today, 'via Telegram');
  PERFORM jt_refresh_stage(v_app);
  UPDATE job_postings SET status = 'applied' WHERE id = p_id;
  RETURN format(E'Logged application #%s\n<b>%s</b> · %s\nLater: /event %s interview',
                v_app, jt_esc(p.title), jt_esc(p.company), v_app);
END $$;

CREATE OR REPLACE FUNCTION jt_bot_dismiss(p_id int) RETURNS text
LANGUAGE plpgsql AS $$
DECLARE
  p job_postings%ROWTYPE;
BEGIN
  SELECT * INTO p FROM job_postings WHERE id = p_id FOR UPDATE;
  IF NOT FOUND THEN
    RETURN format('Posting #%s not found.', p_id);
  END IF;
  IF p.status = 'applied' THEN
    RETURN format('Posting #%s is already an application; not dismissed.', p_id);
  END IF;
  UPDATE job_postings SET status = 'dismissed' WHERE id = p_id;
  RETURN format('Dismissed #%s: %s · %s', p_id, jt_esc(p.title), jt_esc(p.company));
END $$;

CREATE OR REPLACE FUNCTION jt_bot_event(p_args text, p_today date) RETURNS text
LANGUAGE plpgsql AS $$
DECLARE
  m text[];
  a applications%ROWTYPE;
  v_type text;
  v_date date;
  v_stage text;
  v_usage text := 'Usage: /event 12 interview [YYYY-MM-DD] [notes]  (/list shows ids)';
BEGIN
  m := regexp_match(p_args,
    '^(\d+)\s+([A-Za-z_]+)(?:\s+(\d{4}-\d{2}-\d{2}|today|yesterday))?(?:\s+(.*))?$', 'i');
  IF m IS NULL THEN
    RETURN v_usage;
  END IF;
  SELECT * INTO a FROM applications WHERE id = m[1]::int;
  IF NOT FOUND THEN
    RETURN format('Application #%s not found. /list shows your applications.', m[1]);
  END IF;
  v_type := lower(m[2]);
  v_type := CASE v_type
    WHEN 'screen' THEN 'recruiter_screen' WHEN 'recruiter' THEN 'recruiter_screen'
    WHEN 'oa' THEN 'assessment' WHEN 'test' THEN 'assessment'
    WHEN 'reject' THEN 'rejected' WHEN 'ghost' THEN 'ghosted' WHEN 'withdraw' THEN 'withdrawn'
    WHEN 'followup' THEN 'followup_sent' WHEN 'follow_up' THEN 'followup_sent'
    WHEN 'apply' THEN 'applied'
    ELSE v_type END;
  IF v_type NOT IN ('saved', 'applied', 'recruiter_screen', 'assessment', 'interview', 'offer',
                    'rejected', 'withdrawn', 'ghosted', 'followup_sent') THEN
    RETURN format(E'Unknown event "%s".\nUse: screen, oa, interview, offer, rejected, ghosted, withdrawn, followup',
                  jt_esc(m[2]));
  END IF;
  v_date := CASE lower(coalesce(m[3], 'today'))
    WHEN 'today' THEN p_today WHEN 'yesterday' THEN p_today - 1 ELSE NULL END;
  IF v_date IS NULL THEN
    BEGIN
      v_date := m[3]::date;
    EXCEPTION WHEN others THEN
      RETURN format('Invalid date "%s" (use YYYY-MM-DD).', jt_esc(m[3]));
    END;
  END IF;
  INSERT INTO events (application_id, event_type, event_date, notes)
  VALUES (a.id, v_type, v_date, nullif(btrim(m[4]), ''));
  v_stage := jt_refresh_stage(a.id);
  RETURN format(E'#%s %s: %s on %s\nStage now: <b>%s</b>',
                a.id, jt_esc(a.company), v_type, v_date, coalesce(v_stage, '-'));
END $$;

CREATE OR REPLACE FUNCTION jt_bot_add(p_args text, p_today date) RETURNS text
LANGUAGE plpgsql AS $$
DECLARE
  parts text[] := string_to_array(p_args, '|');
  v_company text := btrim(coalesce(parts[1], ''));
  v_role text := btrim(coalesce(parts[2], ''));
  v_source text := lower(btrim(coalesce(nullif(btrim(parts[3]), ''), 'other')));
  v_app int;
BEGIN
  IF v_company = '' OR v_role = '' THEN
    RETURN 'Usage: /add Company | Role | source   (source optional, e.g. referral)';
  END IF;
  IF v_source NOT IN ('referral', 'linkedin', 'careers_page', 'job_board', 'recruiter',
                      'discovered', 'other') THEN
    RETURN format('Unknown source "%s". Use: referral, linkedin, careers_page, job_board, recruiter, other',
                  jt_esc(v_source));
  END IF;
  SELECT id INTO v_app FROM applications
   WHERE lower(company) = lower(v_company) AND lower(role) = lower(v_role)
     AND applied_date = p_today
   ORDER BY id LIMIT 1;
  IF v_app IS NOT NULL THEN
    RETURN format('Already logged today as application #%s.', v_app);
  END IF;
  INSERT INTO applications (company, role, source, applied_date)
  VALUES (left(v_company, 200), left(v_role, 300), v_source, p_today)
  RETURNING id INTO v_app;
  INSERT INTO events (application_id, event_type, event_date, notes)
  VALUES (v_app, 'applied', p_today, 'via Telegram');
  PERFORM jt_refresh_stage(v_app);
  RETURN format('Logged application #%s: %s / %s (%s)',
                v_app, jt_esc(v_company), jt_esc(v_role), v_source);
END $$;

CREATE OR REPLACE FUNCTION jt_bot_list() RETURNS text
LANGUAGE sql STABLE AS $$
  SELECT coalesce(
    E'<b>Active applications</b>\n' || string_agg(
      format('#%s %s / %s [%s] %s', id, jt_esc(company), jt_esc(role),
             coalesce(current_stage, '-'), coalesce(to_char(applied_date, 'DD Mon'), '')),
      E'\n' ORDER BY applied_date DESC NULLS LAST, id DESC),
    'No active applications yet. Use /matches then /apply_123, or /add Company | Role.')
  FROM (
    SELECT * FROM applications
    WHERE coalesce(current_stage, '') NOT IN ('rejected', 'withdrawn', 'ghosted')
    ORDER BY applied_date DESC NULLS LAST, id DESC LIMIT 15
  ) a
$$;

CREATE OR REPLACE FUNCTION jt_bot_matches() RETURNS text
LANGUAGE sql STABLE AS $$
  SELECT coalesce(
    E'<b>Top open matches</b>\n\n' || string_agg(
      format(E'<b>%s</b> · %s · %s\n%s\n/apply_%s   /dismiss_%s',
             round(score)::int,
             CASE WHEN url IS NOT NULL
                  THEN '<a href="' || jt_esc(url) || '">' || jt_esc(title) || '</a>'
                  ELSE jt_esc(title) END,
             jt_esc(company), jt_esc(coalesce(location, '')), id, id),
      E'\n\n' ORDER BY score DESC),
    'No open matches right now.')
  FROM (
    SELECT * FROM job_postings
    WHERE status IN ('new', 'notified') AND score IS NOT NULL
    ORDER BY score DESC LIMIT 5
  ) p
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
    ELSE
      RETURN format(E'Unknown command /%s.\n\n', jt_esc(v_cmd)) || jt_bot_help();
  END CASE;
END $$;

-- Entry point for both the webhook and the backup. Returns NULL if this
-- update was already handled (idempotent across retries and both paths).
CREATE OR REPLACE FUNCTION jt_bot_handle(p_update_id bigint, p_chat_id bigint, p_text text,
                                         p_via text) RETURNS text
LANGUAGE plpgsql AS $$
DECLARE
  v_reply text;
BEGIN
  INSERT INTO telegram_updates (update_id, chat_id, text, via)
  VALUES (p_update_id, p_chat_id, left(p_text, 4000), p_via)
  ON CONFLICT (update_id) DO NOTHING;
  IF NOT FOUND THEN
    RETURN NULL;
  END IF;
  v_reply := left(jt_bot_command(p_text, (now() AT TIME ZONE 'Asia/Singapore')::date), 4000);
  UPDATE telegram_updates SET reply = v_reply WHERE update_id = p_update_id;
  RETURN v_reply;
END $$;
"""

DROPS = """
DROP FUNCTION IF EXISTS jt_bot_handle(bigint, bigint, text, text);
DROP FUNCTION IF EXISTS jt_bot_command(text, date);
DROP FUNCTION IF EXISTS jt_bot_matches();
DROP FUNCTION IF EXISTS jt_bot_list();
DROP FUNCTION IF EXISTS jt_bot_add(text, date);
DROP FUNCTION IF EXISTS jt_bot_event(text, date);
DROP FUNCTION IF EXISTS jt_bot_dismiss(int);
DROP FUNCTION IF EXISTS jt_bot_apply(int, date);
DROP FUNCTION IF EXISTS jt_bot_help();
DROP FUNCTION IF EXISTS jt_refresh_stage(int);
DROP FUNCTION IF EXISTS jt_esc(text);
"""


def _raw(sql: str) -> None:
    # Raw DBAPI cursor: the SQL contains ':' and '%' that SQLAlchemy/psycopg would
    # otherwise treat as bind parameters. No params -> executed verbatim.
    cur = op.get_bind().connection.cursor()
    try:
        cur.execute(sql)
    finally:
        cur.close()


def upgrade() -> None:
    op.create_table(
        "telegram_updates",
        sa.Column("update_id", sa.BigInteger, primary_key=True),
        sa.Column("chat_id", sa.BigInteger, nullable=False),
        sa.Column("text", sa.Text),
        sa.Column("reply", sa.Text),
        sa.Column("via", sa.String(20), nullable=False),
        sa.Column(
            "received_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
    )
    _raw(FUNCTIONS)


def downgrade() -> None:
    _raw(DROPS)
    op.drop_table("telegram_updates")
