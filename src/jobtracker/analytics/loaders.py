"""Load the analytics tables from Postgres (real) or the committed synthetic files (demo)."""

from __future__ import annotations

import csv
import json
from datetime import date, timedelta
from pathlib import Path

import pandas as pd

DATA = Path(__file__).resolve().parents[3] / "data"
DEMO_APPS = DATA / "demo_seed.csv"
DEMO_DISCOVERY = DATA / "demo_discovery.json"

APP_COLS = ["id", "company", "role", "location", "source", "resume_version", "applied_date",
            "current_stage", "posting_id"]  # fmt: skip
EVENT_COLS = ["id", "application_id", "event_type", "event_date", "notes"]
POSTING_COLS = ["id", "source", "company", "title", "location", "url", "status", "score",
                "score_reason", "matched_role", "filter_reason", "first_seen_at",
                "notified_at", "description_status"]  # fmt: skip


def load_db(engine) -> tuple[pd.DataFrame, pd.DataFrame, pd.DataFrame]:
    with engine.connect() as conn:
        apps = pd.read_sql(f"SELECT {', '.join(APP_COLS)} FROM applications", conn)
        events = pd.read_sql(f"SELECT {', '.join(EVENT_COLS)} FROM events", conn)
        postings = pd.read_sql(f"SELECT {', '.join(POSTING_COLS)} FROM job_postings", conn)
    return apps, events, postings


def _shift(d: date, delta: timedelta) -> date:
    return d + delta


def load_demo(today: date | None = None) -> tuple[pd.DataFrame, pd.DataFrame, pd.DataFrame]:
    """Synthetic applications (data/demo_seed.csv), dates shifted so the newest event
    is `today - 2 days`, plus synthetic discovery postings."""
    from jobtracker.stages import derive_current_stage

    today = today or date.today()
    with DEMO_APPS.open(encoding="utf-8") as fh:
        rows = list(csv.DictReader(fh))
    raw_events: list[tuple[int, str, date]] = []
    apps = []
    for i, r in enumerate(rows, start=1):
        applied = date.fromisoformat(r["applied_date"])
        raw_events.append((i, "applied", applied))
        for chunk in filter(None, (r.get("events") or "").split(";")):
            t, _, d = chunk.partition("@")
            raw_events.append((i, t.strip(), date.fromisoformat(d.strip())))
        apps.append(
            {
                "id": i,
                "company": r["company"],
                "role": r["role"],
                "location": r.get("location") or None,
                "source": r.get("source") or "other",
                "resume_version": r.get("resume_version") or None,
                "applied_date": applied,
                "posting_id": None,
            }
        )
    latest = max(d for _, _, d in raw_events)
    delta = (today - timedelta(days=2)) - latest
    events = [
        {"id": n, "application_id": a, "event_type": t, "event_date": _shift(d, delta),
         "notes": None}
        for n, (a, t, d) in enumerate(raw_events, start=1)
    ]  # fmt: skip
    for a in apps:
        a["applied_date"] = _shift(a["applied_date"], delta)
        evs = [(e["event_type"], e["event_date"], e["id"]) for e in events
               if e["application_id"] == a["id"]]  # fmt: skip
        a["current_stage"] = derive_current_stage(evs)
    disc = load_demo_discovery()
    postings = (
        pd.DataFrame(disc["postings"], columns=POSTING_COLS)
        if disc
        else pd.DataFrame(columns=POSTING_COLS)
    )
    if len(postings):
        postings["first_seen_at"] = pd.Timestamp(today)
        postings["notified_at"] = postings["notified_at"].map(
            lambda v: pd.Timestamp(today) if v else None
        )
    # Link a few demo applications to demo postings (source=discovered)
    disc_ids = [p["id"] for p in (disc or {}).get("postings", []) if p["status"] == "applied"]
    for a, pid in zip([a for a in apps if a["source"] == "discovered"], disc_ids, strict=False):
        a["posting_id"] = pid
    return (
        pd.DataFrame(apps, columns=APP_COLS),
        pd.DataFrame(events, columns=EVENT_COLS),
        postings,
    )


def load_demo_discovery() -> dict | None:
    if not DEMO_DISCOVERY.exists():
        return None
    return json.loads(DEMO_DISCOVERY.read_text(encoding="utf-8"))
