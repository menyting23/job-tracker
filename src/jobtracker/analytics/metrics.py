"""Pipeline metrics on plain DataFrames (shared by the real dashboard and the public demo).

Inputs
  apps:   id, company, role, source, resume_version, applied_date, posting_id, ...
  events: id, application_id, event_type, event_date

Definitions (docs/handover.md section 7)
  reply          first recruiter_screen / assessment / interview / offer / rejected
                 (ghosted, withdrawn and followup_sent are not replies)
  applied        has an 'applied' event (saved-only applications are excluded)
  response rate  applied with a reply / applied
  interview rate applied that reached interview / applied
  time-to-reply  first reply date - applied date
  ghost rate     applied, no reply and older than `ghost_days` (or marked ghosted) / applied

Every function takes an explicit `today` so results are reproducible in tests.
"""

from __future__ import annotations

import math
from datetime import date

import pandas as pd

REPLY_TYPES = {"recruiter_screen", "assessment", "interview", "offer", "rejected"}
# Assessment is optional in many pipelines, so it is not a funnel step.
FUNNEL = ["applied", "recruiter_screen", "interview", "offer"]
FUNNEL_LABELS = {
    "applied": "Applied",
    "recruiter_screen": "Recruiter screen",
    "assessment": "Assessment",
    "interview": "Interview",
    "offer": "Offer",
}
STAGE_RANK = {"saved": 0, "applied": 1, "recruiter_screen": 2, "assessment": 3,
              "interview": 4, "offer": 5}  # fmt: skip
TERMINAL = {"rejected", "withdrawn", "ghosted"}
SMALL_SAMPLE = 5


def wilson(successes: int, n: int, z: float = 1.96) -> tuple[float, float]:
    """95% Wilson score interval (well-behaved for small n and 0%/100%)."""
    if n == 0:
        return (0.0, 0.0)
    p = successes / n
    denom = 1 + z**2 / n
    centre = (p + z**2 / (2 * n)) / denom
    half = z * math.sqrt(p * (1 - p) / n + z**2 / (4 * n**2)) / denom
    return (max(0.0, centre - half), min(1.0, centre + half))


def fmt_rate(k: int, n: int) -> str:
    return f"{k / n:.0%} ({k}/{n})" if n else "– (0/0)"


# ---------------------------------------------------------------- per application


def summarize(
    apps: pd.DataFrame,
    events: pd.DataFrame,
    today: date,
    ghost_days: int = 30,
    stale_days: int = 7,
) -> pd.DataFrame:
    """One row per application with derived pipeline facts."""
    cols = [
        "id", "company", "role", "source", "resume_version", "location", "posting_id",
        "current_stage", "applied", "applied_on", "first_reply", "days_to_reply", "replied",
        "max_stage", "interviewed", "offer", "terminal", "active", "last_activity",
        "days_since_activity", "ghosted", "stale",
    ]  # fmt: skip
    if apps.empty:
        return pd.DataFrame(columns=cols)
    ev = events.copy()
    if ev.empty:
        ev = pd.DataFrame(columns=["application_id", "event_type", "event_date", "id"])
    ev["event_date"] = pd.to_datetime(ev["event_date"]).dt.date
    ev = ev.sort_values(["application_id", "event_date", "id"])
    rows = []
    by_app = {k: g for k, g in ev.groupby("application_id")}
    for a in apps.itertuples(index=False):
        g = by_app.get(a.id)
        types = list(g["event_type"]) if g is not None else []
        dates = list(g["event_date"]) if g is not None else []
        applied_dates = [d for t, d in zip(types, dates, strict=True) if t == "applied"]
        applied = bool(applied_dates)
        applied_on = min(applied_dates) if applied_dates else _as_date(a.applied_date)
        reply_dates = [d for t, d in zip(types, dates, strict=True) if t in REPLY_TYPES]
        first_reply = min(reply_dates) if reply_dates else None
        days_to_reply = (first_reply - applied_on).days if first_reply and applied_on else None
        ranks = [STAGE_RANK[t] for t in types if t in STAGE_RANK]
        max_rank = max(ranks) if ranks else None
        max_stage = next((k for k, v in STAGE_RANK.items() if v == max_rank), None)
        current = getattr(a, "current_stage", None)
        terminal = current in TERMINAL
        offer = max_rank is not None and max_rank >= STAGE_RANK["offer"]
        last_activity = max(dates) if dates else applied_on
        since = (today - last_activity).days if last_activity else None
        ghosted = applied and (
            "ghosted" in types
            or (first_reply is None and not terminal and applied_on is not None
                and (today - applied_on).days >= ghost_days)
        )  # fmt: skip
        active = applied and not terminal and not offer and not ghosted
        rows.append(
            {
                "id": a.id,
                "company": a.company,
                "role": a.role,
                "source": a.source,
                "resume_version": getattr(a, "resume_version", None) or "unspecified",
                "location": getattr(a, "location", None),
                "posting_id": getattr(a, "posting_id", None),
                "current_stage": current,
                "applied": applied,
                "applied_on": applied_on,
                "first_reply": first_reply,
                "days_to_reply": days_to_reply,
                "replied": first_reply is not None,
                "max_stage": max_stage,
                "interviewed": max_rank is not None and max_rank >= STAGE_RANK["interview"],
                "offer": offer,
                "terminal": terminal,
                "active": active,
                "last_activity": last_activity,
                "days_since_activity": since,
                "ghosted": ghosted,
                "stale": bool(active and since is not None and since >= stale_days),
            }
        )
    return pd.DataFrame(rows, columns=cols)


def _as_date(v) -> date | None:
    if v is None or (isinstance(v, float) and math.isnan(v)) or v is pd.NaT:
        return None
    return pd.Timestamp(v).date()


def applied_only(summary: pd.DataFrame) -> pd.DataFrame:
    return summary[summary["applied"]] if not summary.empty else summary


# ---------------------------------------------------------------- headline numbers


def kpis(summary: pd.DataFrame) -> dict:
    s = applied_only(summary)
    n = len(s)
    replied = int(s["replied"].sum()) if n else 0
    interviewed = int(s["interviewed"].sum()) if n else 0
    ghosted = int(s["ghosted"].sum()) if n else 0
    ttr = s["days_to_reply"].dropna() if n else pd.Series(dtype=float)
    return {
        "applications": n,
        "saved_only": int((~summary["applied"]).sum()) if len(summary) else 0,
        "replied": replied,
        "response_rate": replied / n if n else None,
        "interviewed": interviewed,
        "interview_rate": interviewed / n if n else None,
        "offers": int(s["offer"].sum()) if n else 0,
        "median_days_to_reply": float(ttr.median()) if len(ttr) else None,
        "active": int(s["active"].sum()) if n else 0,
        "ghosted": ghosted,
        "ghost_rate": ghosted / n if n else None,
        "stale": int(s["stale"].sum()) if n else 0,
    }


# ---------------------------------------------------------------- breakdowns


def funnel(summary: pd.DataFrame) -> pd.DataFrame:
    """Applications reaching at least each stage (by highest stage reached)."""
    s = applied_only(summary)
    rows, prev = [], None
    for stage in FUNNEL:
        rank = STAGE_RANK[stage]
        n = int(s["max_stage"].map(lambda m, r=rank: m is not None and STAGE_RANK[m] >= r).sum())
        rows.append(
            {
                "stage": stage,
                "label": FUNNEL_LABELS[stage],
                "count": n,
                "conversion": (n / prev) if prev else None,
            }
        )
        prev = n
    return pd.DataFrame(rows)


def rate_by(summary: pd.DataFrame, column: str, outcome: str = "replied") -> pd.DataFrame:
    """Rate of `outcome` per group with a Wilson 95% CI and a small-sample flag."""
    s = applied_only(summary)
    out_cols = [column, "n", "k", "rate", "ci_low", "ci_high", "small_sample", "label"]
    if s.empty:
        return pd.DataFrame(columns=out_cols)
    rows = []
    for key, g in s.groupby(column, dropna=False):
        n, k = len(g), int(g[outcome].sum())
        lo, hi = wilson(k, n)
        rows.append(
            {
                column: key if key is not None else "unspecified",
                "n": n,
                "k": k,
                "rate": k / n,
                "ci_low": lo,
                "ci_high": hi,
                "small_sample": n < SMALL_SAMPLE,
                "label": fmt_rate(k, n),
            }
        )
    return pd.DataFrame(rows, columns=out_cols).sort_values(["rate", "n"], ascending=False)


def time_to_reply(summary: pd.DataFrame) -> pd.DataFrame:
    s = applied_only(summary)
    if s.empty:
        return pd.DataFrame(columns=["source", "days_to_reply"])
    return s.loc[s["days_to_reply"].notna(), ["source", "company", "days_to_reply"]]


def stale(summary: pd.DataFrame) -> pd.DataFrame:
    s = summary[summary["stale"]] if not summary.empty else summary
    cols = ["id", "company", "role", "current_stage", "applied_on", "last_activity",
            "days_since_activity", "source"]  # fmt: skip
    return s[cols].sort_values("days_since_activity", ascending=False) if len(s) else s


def likely_ghosted(summary: pd.DataFrame) -> pd.DataFrame:
    """Applied, no reply, past the ghost threshold and not yet closed."""
    if summary.empty:
        return summary
    s = summary[summary["ghosted"] & ~summary["terminal"]]
    cols = ["id", "company", "role", "applied_on", "days_since_activity", "source"]
    return s[cols].sort_values("days_since_activity", ascending=False)


def weekly(summary: pd.DataFrame) -> pd.DataFrame:
    """Applications sent and first replies received per ISO week (Monday start)."""
    s = applied_only(summary)
    if s.empty:
        return pd.DataFrame(columns=["week", "applications", "replies"])

    def week(d):
        ts = pd.Timestamp(d)
        return (ts - pd.Timedelta(days=ts.weekday())).normalize()

    apps = s["applied_on"].dropna().map(week).value_counts()
    replies = s["first_reply"].dropna().map(week).value_counts()
    weeks = sorted(set(apps.index) | set(replies.index))
    full = pd.date_range(weeks[0], weeks[-1], freq="7D") if weeks else []
    return pd.DataFrame(
        {
            "week": full,
            "applications": [int(apps.get(w, 0)) for w in full],
            "replies": [int(replies.get(w, 0)) for w in full],
        }
    )


# ---------------------------------------------------------------- discovery


def discovery_summary(postings: pd.DataFrame, summary: pd.DataFrame) -> dict:
    """Postings by source/status, notified -> applied -> interview, and
    discovered vs self-found response rates."""
    if postings.empty:
        return {"total": 0}
    by_status = postings.groupby(["source", "status"]).size().unstack(fill_value=0)
    passed = postings[postings["status"] != "filtered"]
    notified_ever = (
        postings["status"].isin(["notified", "applied", "dismissed"])
        & postings["notified_at"].notna()
    )
    s = applied_only(summary)
    from_postings = s[s["posting_id"].notna()] if len(s) else s
    filter_reasons = (
        postings.loc[postings["status"] == "filtered", "filter_reason"]
        .fillna("unknown")
        .str.split(":")
        .str[0]
        .value_counts()
    )
    origin = summary.assign(
        origin=summary["source"].map(lambda x: "Discovered" if x == "discovered" else "Self-found")
    )
    return {
        "total": len(postings),
        "passed_filters": len(passed),
        "by_status": by_status,
        "by_company": passed.groupby("company").size().sort_values(ascending=False),
        "filter_reasons": filter_reasons,
        "scores": passed["score"].dropna(),
        "notified": int(notified_ever.sum()),
        "applied": len(from_postings),
        "interviewed": int(from_postings["interviewed"].sum()) if len(from_postings) else 0,
        "origin_rates": rate_by(origin, "origin"),
    }
