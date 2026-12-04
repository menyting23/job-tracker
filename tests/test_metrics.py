from datetime import date

import pandas as pd
import pytest
from sqlalchemy import text

from jobtracker.analytics import loaders
from jobtracker.analytics import metrics as m

TODAY = date(2026, 12, 4)


def frames(spec):
    """spec: list of (source, resume, [(event_type, 'YYYY-MM-DD'), ...])"""
    apps, events, eid = [], [], 1
    for i, (source, resume, evs) in enumerate(spec, start=1):
        stage_events = [(t, date.fromisoformat(d), n) for n, (t, d) in enumerate(evs)]
        from jobtracker.stages import derive_current_stage

        apps.append(
            {
                "id": i,
                "company": f"C{i}",
                "role": "DA",
                "source": source,
                "resume_version": resume,
                "applied_date": None,
                "location": None,
                "posting_id": None,
                "current_stage": derive_current_stage(stage_events),
            }
        )
        for t, d in evs:
            events.append(
                {
                    "id": eid,
                    "application_id": i,
                    "event_type": t,
                    "event_date": date.fromisoformat(d),
                }
            )
            eid += 1
    return pd.DataFrame(apps), pd.DataFrame(events)


SPEC = [
    ("referral", "v1", [("applied", "2026-11-01"), ("recruiter_screen", "2026-11-06"),
                        ("interview", "2026-11-12"), ("offer", "2026-11-20")]),
    ("referral", "v2", [("applied", "2026-11-01"), ("rejected", "2026-11-11")]),
    ("linkedin", "v2", [("applied", "2026-10-01")]),                    # ghosted (>30d)
    ("linkedin", "v2", [("applied", "2026-11-28")]),                    # recent, no reply
    ("linkedin", "v1", [("applied", "2026-11-10"), ("followup_sent", "2026-11-20")]),
    ("careers_page", None, [("saved", "2026-11-15")]),                  # saved only
    # logged out of order: interview entered before the screen
    ("careers_page", "v1", [("applied", "2026-11-01"), ("interview", "2026-11-15"),
                            ("recruiter_screen", "2026-11-08")]),
]  # fmt: skip


@pytest.fixture
def summary():
    apps, events = frames(SPEC)
    return m.summarize(apps, events, TODAY, ghost_days=30, stale_days=7)


def test_kpis(summary):
    k = m.kpis(summary)
    assert k["applications"] == 6 and k["saved_only"] == 1
    assert k["replied"] == 3  # offer path, rejection, out-of-order interview
    assert k["response_rate"] == pytest.approx(0.5)
    assert k["interviewed"] == 2 and k["offers"] == 1
    assert k["ghosted"] == 1
    # replies after 5, 10 and 7 days (out-of-order screen counts as first reply)
    assert k["median_days_to_reply"] == 7


def test_followup_is_not_a_reply(summary):
    row = summary[summary["id"] == 5].iloc[0]
    assert not row["replied"] and row["last_activity"] == date(2026, 11, 20)


def test_rejection_counts_as_reply_but_closes(summary):
    row = summary[summary["id"] == 2].iloc[0]
    assert row["replied"] and row["terminal"] and not row["active"]


def test_funnel_is_monotonic_and_uses_highest_stage(summary):
    f = m.funnel(summary)
    assert list(f["stage"]) == ["applied", "recruiter_screen", "interview", "offer"]
    assert list(f["count"]) == [6, 2, 2, 1]
    assert f["count"].is_monotonic_decreasing
    assert f.loc[3, "conversion"] == pytest.approx(0.5)


def test_rate_by_source_with_ci_and_small_sample(summary):
    r = m.rate_by(summary, "source").set_index("source")
    assert r.loc["referral", "label"] == "100% (2/2)"
    assert r.loc["linkedin", "label"] == "0% (0/3)"
    assert "careers_page" in r.index and r.loc["careers_page", "n"] == 1  # saved excluded
    assert r["small_sample"].all()
    lo, hi = r.loc["referral", ["ci_low", "ci_high"]]
    assert 0.3 < lo < 1.0 and hi == pytest.approx(1.0)


def test_wilson_bounds():
    assert m.wilson(0, 0) == (0.0, 0.0)
    lo, hi = m.wilson(5, 10)
    assert lo < 0.5 < hi and 0 <= lo and hi <= 1
    lo, hi = m.wilson(0, 3)
    assert lo == 0.0 and hi > 0.4


def test_stale_and_ghosted(summary):
    stale_ids = set(m.stale(summary)["id"])
    assert stale_ids == {5, 7}  # 4 is recent; 3 is ghosted, not stale
    assert set(m.likely_ghosted(summary)["id"]) == {3}
    s14 = m.summarize(*frames(SPEC), TODAY, stale_days=15)
    assert set(m.stale(s14)["id"]) == {7}


def test_weekly(summary):
    w = m.weekly(summary)
    assert w["applications"].sum() == 6
    assert w["replies"].sum() == 3
    assert (w["week"].dt.day_of_week == 0).all()


def test_empty_inputs():
    s = m.summarize(pd.DataFrame(), pd.DataFrame(), TODAY)
    assert m.kpis(s)["applications"] == 0
    assert m.funnel(s)["count"].sum() == 0
    assert m.rate_by(s, "source").empty and m.weekly(s).empty


def test_application_with_no_events_is_not_applied():
    apps = pd.DataFrame(
        [
            {
                "id": 1,
                "company": "A",
                "role": "r",
                "source": "other",
                "resume_version": None,
                "applied_date": date(2026, 11, 1),
                "location": None,
                "posting_id": None,
                "current_stage": None,
            }
        ]
    )
    s = m.summarize(apps, pd.DataFrame(), TODAY)
    assert not s.iloc[0]["applied"] and m.kpis(s)["applications"] == 0


def test_demo_loader_is_current_and_consistent():
    apps, events, postings = loaders.load_demo(TODAY)
    assert len(apps) == 40
    assert events["event_date"].max() == date(2026, 12, 2)
    s = m.summarize(apps, events, TODAY)
    assert m.kpis(s)["applications"] == 40
    d = m.discovery_summary(postings, s)
    assert d["total"] > 0 and d["passed_filters"] <= d["total"]


def test_metrics_reconcile_with_sql(session):
    """Dashboard totals must match a manual count from the raw tables (handover §11)."""
    from jobtracker.services import ingest

    with loaders.DEMO_APPS.open() as fh:
        ingest.import_csv(session, fh)
    session.flush()
    conn = session.connection()
    apps = pd.read_sql(text(f"SELECT {', '.join(loaders.APP_COLS)} FROM applications"), conn)
    events = pd.read_sql(text(f"SELECT {', '.join(loaders.EVENT_COLS)} FROM events"), conn)
    k = m.kpis(m.summarize(apps, events, TODAY))
    sql = lambda q: conn.execute(text(q)).scalar()  # noqa: E731
    assert k["applications"] == sql(
        "SELECT count(DISTINCT application_id) FROM events WHERE event_type='applied'"
    )
    assert k["replied"] == sql(
        "SELECT count(DISTINCT application_id) FROM events WHERE event_type IN "
        "('recruiter_screen','assessment','interview','offer','rejected')"
    )
    assert k["interviewed"] == sql(
        "SELECT count(DISTINCT application_id) FROM events WHERE event_type IN "
        "('interview','offer')"
    )
    assert k["offers"] == sql("SELECT count(DISTINCT application_id) FROM events "
                              "WHERE event_type='offer'")  # fmt: skip
