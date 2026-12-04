# job-tracker

A personal job-search tool with two parts:

1. **Tracker**: log every application and track it through the hiring pipeline as an event log, which makes funnel and time-to-reply analysis possible.
2. **Discovery**: every morning, fetch new openings, score them against my CV, and send the best matches to Telegram.

Built with Python 3.12, FastAPI, SQLAlchemy 2, Alembic, Postgres (Neon) with pgvector, fastembed, an OpenAI-compatible LLM (Groq free tier), Telegram and GitHub Actions.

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
| 2. Discovery | Greenhouse + LinkedIn-email fetchers, CV matching, LLM rerank, Telegram digest, daily cron | Done |
| 3. Analytics | SQL views, funnel, response rate by source/resume, time-to-reply, Streamlit dashboard | Planned |
| 4. Reminders | Follow-up rule engine added to the Telegram digest | Planned |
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

## Privacy

`.env`, `profile/` (CV and preferences) and all real data are gitignored. In CI, the CV and preferences come from encrypted secrets. Only synthetic demo data (`data/demo_seed.csv`) is committed.

## Layout

```
src/jobtracker/
  config.py, db.py, models.py, schemas.py, stages.py, profile.py, matching.py, cli.py
  services/ingest.py      quick-add, events, CSV import
  services/discovery.py   fetch → dedupe → filter → score → rerank → digest
  fetchers/               greenhouse.py, linkedin_email.py
  notify/telegram.py
  api/                    FastAPI app + routers
migrations/               Alembic (0001 tracker, 0002 job_postings + pgvector)
tests/                    pytest against real Postgres (fixtures for email parsing)
```
