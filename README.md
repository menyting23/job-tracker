# job-tracker

A personal job-search tool with two parts:

1. **Tracker**: log every application and track it through the hiring pipeline as an event log, which makes funnel and time-to-reply analysis possible.
2. **Discovery**: every morning, fetch new openings, score them against my CV, and send the best matches to Telegram.

**Live demo (synthetic data):** https://job-tracker-dash.streamlit.app/

Built with Python 3.12, FastAPI, Streamlit, Plotly, pandas, SQLAlchemy 2, Alembic, Postgres (Neon) with pgvector, fastembed, an OpenAI-compatible LLM (Groq free tier), Telegram and GitHub Actions.

```
 Sources                    Pipeline                                   Output
 -------                    --------                                   ------
 Greenhouse/Lever/Ashby ─┐   dedupe ─► hard filters ─► embeddings ─►   Telegram daily digest
 LinkedIn alert emails ──┘   (role, location, seniority,   (bge-small,      `jt apply <id>` ─► applications
   (Gmail API, read-only)     job type)                   cosine vs CV)
                                                  └─► LLM rerank top 15 (score + reason; falls back to embeddings)

 jt CLI / FastAPI ─► applications + events (event-sourced stages) ─► Postgres (Neon)
```

## Roadmap

| Phase | Scope | Status |
|---|---|---|
| 1. Foundation | Schema, migrations, API, `jt` CLI, CSV import, demo data, tests, CI | Done |
| 2. Discovery | Greenhouse/Lever/Ashby + LinkedIn-email fetchers, CV matching, LLM rerank, Telegram digest, daily cron | Done |
| 3. Analytics | Funnel, response/interview rates with CIs, time-to-reply, follow-ups, discovery stats, skills-gap analysis, Streamlit dashboard, weekly Telegram skills report | Done |
| 4. Reminders | Follow-up rule engine in the daily Telegram digest, with /done, /snooze and /ghost commands | Done |
| 5–7 | Automation (Gmail event logging, calendar), Intelligence (survival analysis, models), Polish | Planned |

The original design document is in [docs/handover.md](docs/handover.md).

## Quick start (local)

```bash
python3.12 -m venv venv && source venv/bin/activate
pip install -r requirements-dev.txt && pip install -e .
cp .env.example .env
docker compose up -d db          # Postgres 16 + pgvector on :5433 (also creates jobtracker_test)
alembic upgrade head
jt seed                          # 40 synthetic applications
jt list
uvicorn jobtracker.api.main:app --reload   # http://localhost:8000/docs
pytest                           # runs against jobtracker_test
```

> macOS note: the venv is `venv/`, not `.venv/`. On some machines, files inside dot-directories get the `hidden` flag, and Python then ignores the editable-install `.pth` file.

## Logging applications

```bash
jt add "Acme" "ML Engineer" -s linkedin -r v2 -l Singapore   # logs an 'applied' event
jt add "Acme" "Data Analyst" --saved                          # saved, not applied yet
jt event 12 recruiter_screen -n "call with HR"                # stage change
jt event 12 interview -d 2026-12-10
jt show 12
jt import my_applications.csv    # columns: company, role, location, job_url, source,
                                 # resume_version, applied_date, salary_range, events, notes
                                 # events: "recruiter_screen@2026-10-01;interview@2026-10-10"
```

Stage changes are stored as events, and `current_stage` is derived from them: the latest event by date wins, so events logged out of order still give the right stage. Duplicates are detected by job URL, or by company + role + applied date. Re-applying to the same company is allowed.

## Discovery

```bash
jt discover --dry-run     # fetch + score + print; no writes, no Telegram
jt discover               # send the digest; posts are marked 'notified'
jt discover --rescore     # re-score unsent postings after editing preferences
jt postings --status new
jt apply 427              # turn a posting into an application (source=discovered)
jt dismiss 499
```

**Matching**
1. **Hard filters**, defined in `profile/preferences.yaml` (template: [config/preferences.example.yaml](config/preferences.example.yaml)):
   - Role keywords.
   - Location: Singapore ×1.0, Remote APAC ×0.9, Bangkok ×0.75.
   - Job type and seniority. Internships skip the seniority filter.
   - Excluded titles, and remote roles restricted to other regions.
2. **Embedding similarity** between the posting and the CV, using the local `BAAI/bge-small-en-v1.5` model via fastembed. No API key needed.
3. **LLM rerank** of the top 15 postings in one batched call, which returns a 0–100 score and a short reason for each. If the call fails or no key is set, the embedding scores are used instead.
4. **Final score** = base score × role weight × location weight × watchlist boost. Postings below `min_score` are never sent.

**Sources** (in [config/companies.yaml](config/companies.yaml)):
- **Public job-board APIs** (Greenhouse, Lever, Ashby) for about 25 tech companies with Singapore/APAC roles, such as OpenAI, Databricks, Datadog, Supabase, ClickHouse, GitLab and Agoda. Tech only: no banks, fintech or crypto.
- **LinkedIn job-alert emails**, read through the Gmail API with the `gmail.readonly` scope. Google, Meta, Microsoft, Shopee and Sea have no public jobs API, so this is how they're covered.
- LinkedIn itself is **not** scraped, because that breaks its terms of service.

### One-time setup

| What | How |
|---|---|
| Telegram | Create a bot with @BotFather, put the token in `.env`, send the bot a message, then run `jt telegram-chat-id` and `jt telegram-test` |
| LLM | Get a free key at console.groq.com, then set `LLM_API_KEY`. Any OpenAI-compatible endpoint works if you change `LLM_BASE_URL` / `LLM_MODEL`. |
| Gmail | In Google Cloud: enable the Gmail API, create an External consent screen **published to production** (in Testing mode, refresh tokens expire after 7 days), and create a Desktop OAuth client. Then run `jt gmail-auth` and `jt gmail-check`. |
| Neon | `neon init`, then `neon deploy`, which writes `DATABASE_URL` (pooled, for the app) and `DATABASE_URL_UNPOOLED` (direct, for Alembic) to `.env`. Then run `alembic upgrade head`. |

The Neon CLI is a Node tool, which is why the repo has `neon.ts` and `package.json`. The app itself is pure Python.

### Daily schedule

[`.github/workflows/discovery.yml`](.github/workflows/discovery.yml) runs at **01:00 UTC (09:00 SGT)** and can also be triggered manually, with an optional dry run. It needs these repository secrets:

`DATABASE_URL`, `DATABASE_URL_UNPOOLED`, `TELEGRAM_BOT_TOKEN`, `TELEGRAM_CHAT_ID`, `LLM_API_KEY`, `PROFILE_CV_TEXT`, `PROFILE_PREFS_YAML`, and optionally `GMAIL_CLIENT_ID`, `GMAIL_CLIENT_SECRET`, `GMAIL_REFRESH_TOKEN`.

## Follow-up reminders

The daily digest starts with a **Follow-ups due** section (sent even on days with no new job matches):

| Rule | When |
|---|---|
| Follow up | Applied, no reply or activity for 7 days |
| Check in | Recruiter screen or assessment, no update for 5 days |
| Thank-you / nudge | Interview done, no update for 3 days |
| Ghosted? | No activity for 30 days (you confirm with `/ghost_N`) |
| Interview prep | An interview is dated tomorrow or today. Log it ahead with `/event 12 interview 2026-12-20 notes` |

How it works:
- Each reminder is created once per stage. It closes automatically when the application moves on, when you log a follow-up, or when the interview has passed.
- If you ignore a reminder, it comes back every 3 days. Interview prep shows every day it applies.
- Reply `/done_N` (logs a follow-up), `/snooze_N` (3 days) or `/ghost_N` (closes the application as ghosted). `/reminders` lists everything open.
- Same from the terminal: `jt reminders`, `jt done N`, `jt snooze N`, `jt ghost N`.
- Thresholds are settings: `REMINDER_APPLIED_DAYS`, `REMINDER_SCREEN_DAYS`, `REMINDER_INTERVIEW_DAYS`, `REMINDER_GHOST_DAYS` and `REMINDER_REPEAT_DAYS`.
- The rules are in `src/jobtracker/reminders.py` and are tested with a fixed "today".

## Telegram bot commands

Reply to the bot (@findyouajob_bot) to log things without a terminal:

| Command | What it does |
|---|---|
| `/apply_123` (tap it in the digest) | Log an application for posting 123 |
| `/dismiss_123` | Hide posting 123 |
| `/matches` | Top 5 open matches |
| `/list` | Active applications with their ids |
| `/event 12 interview [YYYY-MM-DD] [notes]` | Log a stage change (`screen`, `oa`, `interview`, `offer`, `rejected`, `ghosted`, `withdrawn`, `followup`) |
| `/add Company \| Role \| source` | Log an application you found yourself |
| `/reminders`, `/done_5`, `/snooze_5`, `/ghost_5` | Follow-up reminders (see above) |
| `/have_7 …`, `/some_7 …`, `/nohave_7`, `/evidence` | Answer the weekly skills question (see Skill evidence) |

How it works:
- **Instant:** Telegram calls a webhook on a [Neon Function](bot/index.ts), which runs next to the database. It checks Telegram's secret-token header and only accepts your chat id.
- **Shared logic:** the commands are Postgres functions (`jt_bot_*`, migration 0004), so the webhook (TypeScript) and the Python backup behave identically.
- **No double handling:** each Telegram `update_id` is recorded once, so a message never runs twice.
- **Retries:** the database change and the reply commit together. If either fails, the webhook returns 500 and Telegram retries.
- **Backup at 09:00 SGT:** `jt telegram-sync` checks Telegram for undelivered messages. If there are any, it temporarily removes the webhook, handles the queue with `getUpdates`, then restores the webhook.

Setup:
1. Add `TELEGRAM_WEBHOOK_SECRET` (a random string) to `.env`.
2. Run `alembic upgrade head`, then `neon deploy --env .env`.
3. Set `TELEGRAM_WEBHOOK_URL=<function url>/telegram`, then run `jt telegram-webhook --set`.
4. Add both values as GitHub secrets.
5. `jt telegram-webhook` shows the webhook status, and `jt telegram-webhook --delete` falls back to daily polling only.

## Analytics dashboard

```bash
jt dashboard            # real data (Neon) with a Real/Demo toggle and logging forms
jt dashboard --demo     # synthetic data only
jt stats                # text summary
```

Tabs:
- **Overview:** applications, response rate, interview rate, offers, median days to reply, ghost rate and weekly activity.
- **Pipeline:** the funnel (by highest stage reached), response and interview rates by source and resume version with 95% Wilson intervals (groups with n < 5 are greyed out), and days to first reply.
- **Follow-ups:** applications quiet for N days, plus likely-ghosted ones.
- **Discovery:** postings by source and status, why postings were filtered out, top companies, score distribution, sent → applied → interview, discovered vs self-found response rate, and Apply/Dismiss buttons.
- **Skills gap:** see below.
- **Log:** quick-add and stage-change forms (real mode only).

Metric definitions follow [docs/handover.md](docs/handover.md) §7:
- A *reply* is the first screen, assessment, interview, offer or rejection. Follow-ups and ghosting don't count.
- Rates use applications that have an `applied` event as the denominator.

Metrics are computed in pandas (`analytics/metrics.py`) so the same code serves the database and the demo files. A test checks the totals against raw SQL counts.

**Public demo:** https://job-tracker-dash.streamlit.app/. To redeploy, deploy `app/dashboard.py` on Streamlit Community Cloud with no secrets. It uses `app/requirements.txt` and shows only the synthetic data generated by `scripts/make_demo_data.py`.

## Skills gap

```bash
jt skills                     # report: missing skills and in-demand skills you have
jt skills --role "Data Engineer" --min-score 60
jt skills --backfill          # extract skills for postings that don't have them yet
jt skills --send              # send the weekly Telegram report
```

How it works:
- **Posting skills:** skills are extracted from every posting that passed your filters. The LLM handles 3 postings per call, marks each skill required or nice-to-have, and paces itself around Groq's free-tier tokens-per-minute limit. If the LLM fails, a curated taxonomy of about 150 skills with aliases (`k8s` → Kubernetes) is used instead.
- **Your skills:** your CV is analysed the same way. The result is cached until the CV changes, and implied skills are added (GitLab CI → Git, CI/CD).
- **Matching:** a skill counts as covered if it matches a CV skill exactly or is very close in meaning (embedding similarity ≥ 0.88).
- **Weighting:**
  - Postings with a full description count 1.0, title-only postings 0.3.
  - Better matches count slightly more.
  - Each company counts 1/√n per posting, so one employer's boilerplate can't dominate.
- **Weekly message:** `.github/workflows/skills.yml` runs Mondays at 09:30 SGT. It sends the top missing skills with the week-over-week change, plus your in-demand strengths.

Caveats: the results reflect the companies and alerts you track, not the whole market. Skills you have but didn't put on your CV will show as missing, which is still a hint to add them.

### Skill evidence and /hiring-panel

A gap isn't always a missing skill. Sometimes the resume just doesn't show it. The report sorts every in-demand skill into one of these groups:

| Status | Meaning |
|---|---|
| `add_to_cv` | You confirmed you have it, but the resume never mentions it. The report gives a suggested bullet. |
| `listed_only` | It's in the resume's skills section, but no experience bullet proves it |
| `to_learn` | You said you don't have it, or only a little (`partial`) |
| `unknown` | Not asked yet |

How to answer:
- **The weekly Telegram report** asks about the top 2 unanswered gaps. Reply `/have_N where and what you did`, `/some_N …` or `/nohave_N`. Or answer by name: `/have Docker | details`.
- **From the terminal:** `jt evidence SKILL have --detail "..." --bullet "..."`. `jt evidence` lists everything.
- **Suggested bullets** are written by the LLM from your own note and CV only. Unknown facts become `[ADD: ...]`.

`jt skills --panel-brief brief.md` writes a target-job brief for the `/hiring-panel` skill, so the panel reviews your resume against real postings instead of assumed ones. It contains:
- the most-requested skills from your matched postings
- the facts you confirmed (so they can be used without inventing anything)
- the real gaps it must not claim
- three example postings

Then run `/hiring-panel profile/Menila_Ting_Resume_AIE.pdf brief.md` in opencode.

### LinkedIn job descriptions (optional, best effort)

LinkedIn alert emails contain only a title, company and location. With `linkedin_descriptions: true` in `config/companies.yaml`, or `LINKEDIN_DESCRIPTIONS=1` (a repository *variable* for the cloud run):
- Discovery fetches descriptions for LinkedIn postings that passed the filters, from LinkedIn's public guest job page, with no login or account.
- It runs slowly: about 4–6 s between requests, at most 20 per run. It stops after two rate-limit responses and retries a posting up to 3 times.
- Use `jt fetch-descriptions` to catch up from your own machine, where blocks are rarer.
- Automated access is against LinkedIn's User Agreement, so it is **off by default** and used at your own discretion.

## Privacy

`.env`, `profile/` (CV and preferences) and all real data are gitignored. In CI, the CV and preferences come from encrypted secrets. Only synthetic demo data (`data/demo_seed.csv`) is committed.

## Layout

```
src/jobtracker/
  config.py, db.py, models.py, schemas.py, stages.py, profile.py, matching.py, cli.py
  services/ingest.py      quick-add, events, CSV import
  services/discovery.py   fetch → dedupe → filter → descriptions → score → rerank → digest → skills
  services/skills.py      skill extraction (LLM + taxonomy), CV skills, weekly report
  analytics/              metrics.py, skills_gap.py, loaders.py (DB or demo files)
  skills_taxonomy.py
  fetchers/               greenhouse.py, lever.py, ashby.py, linkedin_email.py, linkedin_page.py
  notify/telegram.py
  bot.py                  Telegram command backup sync + webhook management
  api/                    FastAPI app + routers
app/dashboard.py          Streamlit dashboard
bot/index.ts              Neon Function: Telegram webhook (instant bot commands)
scripts/make_demo_data.py synthetic demo data
migrations/               Alembic (0001 tracker, 0002 job_postings + pgvector, 0003 skills, 0004 bot commands, 0005 reminders, 0006 skill evidence)
tests/                    pytest against real Postgres (fixtures for email parsing)
```
