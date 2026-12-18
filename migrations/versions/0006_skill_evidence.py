"""Skill evidence: experience you have but your CV doesn't show (Phase 3 extension).

`skill_evidence` stores, per skill, what you told the bot (or the chat): have /
partial / none, where you used it, and a suggested CV bullet. The weekly skills
report asks about the top unanswered gaps ('asked'), and you answer in Telegram:

    /have_7 Dockerised the model inference service at my last job
    /some_7 basic kubectl only
    /nohave_7
    /have Docker | details        (by name)
    /evidence                     (list)

Revision ID: 0006
Revises: 0005
"""

import importlib.util
from pathlib import Path

import sqlalchemy as sa
from alembic import op

revision = "0006"
down_revision = "0005"
branch_labels = None
depends_on = None

FUNCTIONS = r"""
CREATE OR REPLACE FUNCTION jt_evidence_set(p_ref text, p_status text, p_detail text)
RETURNS text LANGUAGE plpgsql AS $$
DECLARE
  m text[];
  v_skill text;
  v_detail text := nullif(btrim(coalesce(p_detail, '')), '');
  e skill_evidence%ROWTYPE;
BEGIN
  IF p_ref ~ '^\d+$' THEN
    SELECT * INTO e FROM skill_evidence WHERE id = p_ref::int FOR UPDATE;
    IF NOT FOUND THEN
      RETURN format('Question #%s not found. /evidence lists them.', p_ref);
    END IF;
  ELSE
    v_skill := btrim(coalesce(p_ref, ''));
    IF v_skill = '' THEN
      RETURN 'Usage: /have_7 where and what you did   or   /have Docker | where and what';
    END IF;
    SELECT * INTO e FROM skill_evidence WHERE skill_key = lower(v_skill) FOR UPDATE;
    IF NOT FOUND THEN
      INSERT INTO skill_evidence (skill_key, skill, status, source)
      VALUES (lower(v_skill), left(v_skill, 100), 'asked', 'telegram')
      RETURNING * INTO e;
    END IF;
  END IF;
  IF p_status IN ('have', 'partial') AND v_detail IS NULL THEN
    RETURN format(E'Tell me where and what you did, e.g.\n/%s_%s Dockerised the model API and deployed it on GCP',
                  CASE p_status WHEN 'have' THEN 'have' ELSE 'some' END, e.id);
  END IF;
  UPDATE skill_evidence
     SET status = p_status,
         detail = coalesce(v_detail, detail),
         bullet = CASE WHEN v_detail IS NOT NULL THEN NULL ELSE bullet END,
         source = 'telegram',
         updated_at = now()
   WHERE id = e.id;
  RETURN CASE p_status
    WHEN 'have' THEN format(E'Saved: you have <b>%s</b>. It will move to "Add to your CV" in Monday''s report, with a suggested bullet.', jt_esc(e.skill))
    WHEN 'partial' THEN format('Saved: some <b>%s</b> experience. I''ll list it as a gap to strengthen.', jt_esc(e.skill))
    ELSE format('Saved: <b>%s</b> is a real gap to learn.', jt_esc(e.skill)) END;
END $$;

CREATE OR REPLACE FUNCTION jt_bot_evidence() RETURNS text
LANGUAGE sql STABLE AS $$
  SELECT coalesce(
    E'<b>Skill evidence</b>\n' || string_agg(
      format('#%s %s: %s%s', id, jt_esc(skill),
             CASE status WHEN 'asked' THEN 'unanswered' ELSE status END,
             CASE WHEN detail IS NOT NULL THEN ' (' || jt_esc(left(detail, 80)) || ')' ELSE '' END),
      E'\n' ORDER BY CASE status WHEN 'asked' THEN 0 ELSE 1 END, skill),
    'No skill evidence yet.')
  FROM skill_evidence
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
      || E'/ghost_5 - close the application as ghosted\n'
      || E'/have_7 where+what - I have this skill (from the weekly skills question)\n'
      || E'/some_7 details - some experience   /nohave_7 - a real gap\n'
      || E'/have Docker | details - same, by skill name\n'
      || E'/evidence - your skill answers'
$$;

CREATE OR REPLACE FUNCTION jt_bot_command(p_text text, p_today date) RETURNS text
LANGUAGE plpgsql AS $$
DECLARE
  m text[];
  v_cmd text;
  v_args text;
  v_id text;
  v_ref text;
  v_detail text;
BEGIN
  m := regexp_match(btrim(coalesce(p_text, '')), '^/([A-Za-z]+)(?:_(\d+))?(?:@\w+)?\s*(.*)$', 's');
  IF m IS NULL THEN
    RETURN E'I only understand commands.\n\n' || jt_bot_help();
  END IF;
  v_cmd := lower(m[1]);
  v_args := btrim(coalesce(m[2], '') || ' ' || coalesce(m[3], ''));
  v_id := substring(v_args from '^(\d+)');
  IF v_cmd IN ('have', 'some', 'nohave') THEN
    IF m[2] IS NOT NULL THEN
      v_ref := m[2];
      v_detail := m[3];
    ELSE
      v_ref := btrim(split_part(m[3], '|', 1));
      v_detail := nullif(btrim(substring(m[3] from position('|' in m[3]) + 1)), '');
      IF position('|' in m[3]) = 0 THEN v_detail := NULL; END IF;
    END IF;
    RETURN jt_evidence_set(v_ref,
      CASE v_cmd WHEN 'have' THEN 'have' WHEN 'some' THEN 'partial' ELSE 'none' END, v_detail);
  END IF;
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
    WHEN 'evidence', 'skills' THEN
      RETURN jt_bot_evidence();
    ELSE
      RETURN format(E'Unknown command /%s.\n\n', jt_esc(v_cmd)) || jt_bot_help();
  END CASE;
END $$;
"""

DROPS = """
DROP FUNCTION IF EXISTS jt_bot_evidence();
DROP FUNCTION IF EXISTS jt_evidence_set(text, text, text);
"""


def _raw(sql: str) -> None:
    cur = op.get_bind().connection.cursor()
    try:
        cur.execute(sql)
    finally:
        cur.close()


def upgrade() -> None:
    op.create_table(
        "skill_evidence",
        sa.Column("id", sa.Integer, primary_key=True),
        sa.Column("skill_key", sa.String(100), nullable=False, unique=True),
        sa.Column("skill", sa.String(100), nullable=False),
        sa.Column("status", sa.String(20), nullable=False, server_default="asked"),
        sa.Column("detail", sa.Text),
        sa.Column("bullet", sa.Text),
        sa.Column("source", sa.String(20), nullable=False, server_default="chat"),
        sa.Column("asked_on", sa.Date),
        sa.Column(
            "updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.CheckConstraint(
            "status IN ('asked', 'have', 'partial', 'none')", name="ck_skill_evidence_status"
        ),
    )
    _raw(FUNCTIONS)


def downgrade() -> None:
    _raw(DROPS)
    spec = importlib.util.spec_from_file_location(
        "m0005", Path(__file__).with_name("0005_reminders.py")
    )
    m0005 = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m0005)
    _raw(m0005.FUNCTIONS)
    op.drop_table("skill_evidence")
