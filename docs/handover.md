# Job Application Pipeline Tracker: Handover

**Status:** Scoped and designed; implementation not started
**Last updated:** 3 Dec 2026

---

## 1. Purpose

A personal analytics tool that logs every job application, tracks it through the hiring pipeline, and turns that history into insights and follow-up reminders. It answers questions such as:

- Which sources (referral, LinkedIn, company site) actually get replies?
- How long do companies typically take to respond?
- Which applications have gone quiet and need a nudge?
- Is search effort paying off week over week?

It doubles as a portfolio project: data model, SQL analytics, dashboard, scheduled automation, and an optional ML layer.

## 2. Success Criteria

| Goal | Measurable outcome |
|---|---|
| Single source of truth | 100% of applications logged with full stage history |
| Low-friction input | Logging an application takes under 30 seconds |
| No missed follow-ups | Daily reminder lists every application past its threshold |
| Actionable insight | At least one data-backed strategy change |

## 3. Scope

### In scope (MVP)
- Application logging (quick-add form plus CSV import)
- Event-based stage tracking
- Dashboard: funnel, response rate by source/resume version, time-to-reply, stale applications
- Rule-based follow-up reminders via a daily digest

### Stretch
- Gmail parsing to auto-log events (LLM or classifier)
- Survival analysis of time-to-reply
- Reply-likelihood model
- LLM-generated weekly summary

### Out of scope
- Multi-user support or authentication
- Scraping job boards
- Auto-sending follow-up emails (reminders only)

## 4. Architecture

```
Input layer            Storage            Processing             Output layer
-----------            -------            ----------             ------------
Quick-add form   ->                  ->   Metrics engine    ->   Streamlit dashboard
CSV / Sheets     ->   SQLite         ->   Reminder rules    ->   Daily digest (email/Telegram)
Gmail parser     ->   (Postgres      ->   ML model (opt.)   ->   Calendar events
                       later)
```

## 5. Tech Stack

| Layer | MVP choice | Upgrade path |
|---|---|---|
| Storage | SQLite | PostgreSQL |
| Backend | Python scripts | FastAPI + SQLAlchemy |
| Analytics | pandas + SQL views | same |
| Dashboard | Streamlit + Plotly | React + Plotly |
| Scheduling | cron | GitHub Actions |
| Notifications | SMTP email | Telegram bot, Google Calendar API |
| Packaging | venv | Docker + docker-compose |
| Quality | pytest | CI via GitHub Actions |

**Open decision:** final stack (simple vs. production-style) has not been confirmed. The MVP column is the default recommendation.

## 6. Data Model

Stage changes are stored as an **event log**, not an overwritten status column. This is what makes time-to-reply and funnel metrics possible.

```sql
CREATE TABLE applications (
    id              INTEGER PRIMARY KEY,
    company         TEXT NOT NULL,
    role            TEXT NOT NULL,
    location        TEXT,
    job_url         TEXT,
    source          TEXT,            -- referral, linkedin, careers_page, ...
    resume_version  TEXT,
    applied_date    DATE,
    referrer_id     INTEGER REFERENCES contacts(id),
    salary_range    TEXT,
    current_stage   TEXT,            -- denormalised from latest event
    created_at      TIMESTAMP DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE events (
    id              INTEGER PRIMARY KEY,
    application_id  INTEGER NOT NULL REFERENCES applications(id),
    event_type      TEXT NOT NULL,   -- applied, recruiter_screen, assessment,
                                     -- interview, offer, rejected, withdrawn,
                                     -- followup_sent, ghosted
    event_date      DATE NOT NULL,
    notes           TEXT
);

CREATE TABLE contacts (
    id              INTEGER PRIMARY KEY,
    name            TEXT NOT NULL,
    company         TEXT,
    role            TEXT,
    channel         TEXT
);

CREATE TABLE reminders (
    id              INTEGER PRIMARY KEY,
    application_id  INTEGER NOT NULL REFERENCES applications(id),
    rule_triggered  TEXT NOT NULL,
    due_date        DATE NOT NULL,
    status          TEXT DEFAULT 'pending'   -- pending, sent, done
);
```

**Pipeline stages:** Saved → Applied → Recruiter Screen → Online Assessment → Interview Rounds → Offer. Terminal states: Rejected, Withdrawn, Ghosted.

## 7. Metric Definitions

| Metric | Definition |
|---|---|
| Response rate | Applications with any non-automated reply ÷ total applied |
| Interview rate | Applications reaching a human interview ÷ total applied |
| Time-to-reply | First reply date − applied date (exclude auto-confirmations) |
| Ghost rate | Applications with no reply after N days (default 30) ÷ total applied |

Always display counts alongside rates; personal datasets are small and percentages swing widely.

## 8. Reminder Rules (defaults, configurable)

| Condition | Action |
|---|---|
| Applied, no reply for 7 days | Suggest a polite follow-up |
| Recruiter screen done, no update for 5 days | Send a check-in |
| Interview done, no update for 3 days | Send a thank-you or nudge |
| No activity for 30 days | Propose marking as Ghosted (confirm manually) |
| Interview tomorrow | Prep reminder with company notes |

Once enough data exists, calibrate the follow-up threshold from the observed median time-to-reply.

## 9. Suggested Repo Structure

```
job-tracker/
├── README.md
├── requirements.txt
├── .env.example
├── data/
│   ├── tracker.db            # gitignored (personal data)
│   └── demo_seed.csv         # synthetic data for public demo
├── src/
│   ├── db.py                 # connection + schema creation
│   ├── ingest.py             # quick-add, CSV import
│   ├── metrics.py            # funnel, time-to-reply, source breakdown
│   ├── reminders.py          # rule engine
│   ├── notify.py             # email / Telegram
│   └── gmail_parser.py       # stretch
├── app/
│   └── dashboard.py          # Streamlit
├── tests/
│   ├── test_metrics.py
│   └── test_reminders.py
└── .github/workflows/
    └── daily_digest.yml
```

## 10. Implementation Plan

| Phase | Scope | Deliverable |
|---|---|---|
| 1. Foundation | Schema, quick-add form, seed data | Working DB and input flow |
| 2. Analytics | SQL views, funnel, time-to-reply, source breakdown | Interactive dashboard |
| 3. Reminders | Rule engine, scheduled digest | Daily notification |
| 4. Automation | Gmail parsing, calendar sync | Hands-free event logging |
| 5. Intelligence | Survival analysis, reply model, weekly summary | Insight layer |
| 6. Polish | Docker, tests, README, demo data, screenshots | Portfolio-ready repo |

**Recommended first step:** create the schema, then start logging real applications immediately. History accumulated while building is what makes later analysis meaningful.

## 11. Testing Checklist

- [ ] Unit tests for funnel conversion, time deltas, and stale detection
- [ ] Edge cases: applications with no events, out-of-order dates, duplicates, re-applications to the same company
- [ ] Reminder tests using a fixed "today" date
- [ ] Dashboard totals reconcile with a manual count from the raw table

## 12. Risks and Limitations

- **Small sample size:** rates are noisy; show counts and confidence intervals where possible.
- **Selection bias:** applications are not randomly assigned to sources, so findings are correlational.
- **Data hygiene:** insights degrade if events are not logged promptly.
- **Privacy:** keep the database and any recruiter details out of the public repo; use synthetic data for demos.

## 13. Stretch Features: Notes

1. **Gmail auto-logging:** Gmail API plus LLM/classifier to detect confirmations, rejections, interview invites, and assessment links, then create events. Needs OAuth setup and a confidence threshold with manual review for low-confidence matches.
2. **Reply-likelihood model:** logistic regression or gradient boosting on source, seniority, company size, days since applied, resume version. Use cross-validation and treat output as a ranking aid, not a prediction.
3. **Survival analysis:** Kaplan-Meier curve of time-to-reply to estimate the probability of hearing back after X days.
4. **Resume A/B comparison:** compare response rates with confidence intervals; flag when the sample is too small.

## 14. Deliverables

- GitHub repo with README, architecture diagram, and setup instructions
- Dashboard demo (live or recorded) using synthetic data
- Short write-up of findings from the real pipeline
- One-command Docker setup

## 15. Example Resume Bullets (fill in after building)

- Built an end-to-end job-application analytics tool (Python, SQL, Streamlit) tracking stage progression, response rates, and time-to-reply across *N* applications.
- Designed an event-sourced data model enabling funnel and survival-style analysis of the hiring pipeline.
- Automated follow-up reminders with scheduled jobs; parsed Gmail with an LLM to log events at *X*% accuracy.
- Found that referral applications converted at *Y*× the rate of cold applications and reallocated search effort accordingly.

## 16. Open Questions / Next Actions

- [ ] Confirm stack (SQLite + Streamlit MVP vs. Postgres + FastAPI)
- [ ] Choose reminder channel (email, Telegram, or calendar)
- [ ] Decide whether to back-fill existing applications into the database
- [ ] Create the repo and commit the schema
- [ ] Build the quick-add input flow
