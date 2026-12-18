"""Job-tracker dashboard (Phase 3).

    streamlit run app/dashboard.py        # or: jt dashboard

Real mode reads Postgres (DATABASE_URL). Without a database, or with
JT_DEMO_ONLY=1 (the public Streamlit Cloud demo), it shows synthetic data only.
"""

from __future__ import annotations

import os
import sys
from datetime import date, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

import pandas as pd  # noqa: E402
import plotly.express as px  # noqa: E402
import plotly.graph_objects as go  # noqa: E402
import streamlit as st  # noqa: E402

from jobtracker.analytics import loaders, skills_gap  # noqa: E402
from jobtracker.analytics import metrics as m  # noqa: E402

st.set_page_config(page_title="Job tracker", layout="wide")

TODAY = date.today()
ROLE_ORDER = ["AI/ML Engineer", "Data Analyst", "Data Engineer", "Software Engineer"]


# ---------------------------------------------------------------- data access


def demo_only() -> bool:
    if os.environ.get("JT_DEMO_ONLY", "").lower() in {"1", "true", "yes"}:
        return True
    try:
        if str(st.secrets.get("JT_DEMO_ONLY", "")).lower() in {"1", "true", "yes"}:
            return True
    except Exception:  # no secrets file
        pass
    return False


@st.cache_resource(show_spinner=False)
def real_engine():
    """Engine if a database is configured and reachable, else None."""
    if demo_only():
        return None
    try:
        from sqlalchemy import text

        from jobtracker.db import get_engine

        eng = get_engine()
        with eng.connect() as c:
            c.execute(text("SELECT 1 FROM applications LIMIT 1"))
        return eng
    except Exception:
        return None


@st.cache_data(ttl=60, show_spinner="Loading data…")
def load(mode: str):
    if mode == "Real":
        return loaders.load_db(real_engine())
    return loaders.load_demo(TODAY)


@st.cache_data(ttl=300, show_spinner="Building skills report…")
def skills_report_real(role: str | None, min_score: float | None):
    from jobtracker.config import get_settings
    from jobtracker.db import session_scope
    from jobtracker.profile import load_profile
    from jobtracker.services import skills as sk

    warnings: list[str] = []
    settings = get_settings()
    with session_scope() as s:
        report, cv, covered = sk.build_gap_report(
            s, settings, load_profile(settings).cv_text, warnings, role=role, min_score=min_score
        )
    return report, cv, sorted(covered), warnings


def skills_report_demo(role: str | None, min_score: float | None):
    disc = loaders.load_demo_discovery() or {"postings": [], "cv_skills": []}
    postings = [p for p in disc["postings"] if p.get("skills")]
    report = skills_gap.build_report(postings, disc["cv_skills"], role=role, min_score=min_score)
    return report, disc["cv_skills"], [], []


def clear_caches():
    load.clear()
    skills_report_real.clear()


# ---------------------------------------------------------------- sidebar

engine = real_engine()
st.sidebar.title("Job tracker")
if engine is None:
    mode = "Demo"
    st.sidebar.info(
        "Demo mode: synthetic data only."
        if demo_only()
        else "No database configured: showing synthetic demo data."
    )
else:
    mode = st.sidebar.radio(
        "Data",
        ["Real", "Demo"],
        horizontal=True,
        help="Demo shows synthetic data (safe for screenshots).",
    )
apps_df, events_df, postings_df = load(mode)

sources = sorted(apps_df["source"].dropna().unique()) if len(apps_df) else []
pick_sources = st.sidebar.multiselect("Sources", sources, default=sources)
since = st.sidebar.date_input("Applied since", value=TODAY - timedelta(days=180))
stale_days = st.sidebar.slider("Follow-up after (days without activity)", 3, 30, 7)
ghost_days = st.sidebar.slider("Ghosted after (days without reply)", 14, 60, 30)
if st.sidebar.button("Refresh data"):
    clear_caches()
    st.rerun()

summary = m.summarize(apps_df, events_df, TODAY, ghost_days=ghost_days, stale_days=stale_days)
if len(summary):
    summary = summary[
        summary["source"].isin(pick_sources)
        & summary["applied_on"].map(lambda d: d is None or d >= since)
    ]
k = m.kpis(summary)


def pct(v):
    return "–" if v is None else f"{v:.0%}"


# ---------------------------------------------------------------- tabs

tab_names = ["Overview", "Pipeline", "Follow-ups", "Discovery", "Skills gap"]
if mode == "Real":
    tab_names.append("Log")
tabs = dict(zip(tab_names, st.tabs(tab_names), strict=True))

with tabs["Overview"]:
    if mode == "Demo":
        st.caption("Synthetic demo data. Companies, people and outcomes are fictional.")
    if k["applications"] == 0:
        st.info(
            "No applications logged yet. Use the **Log** tab, `jt add`, or `jt apply <id>` "
            "for postings from the Telegram digest."
        )
    c = st.columns(6)
    c[0].metric("Applications", k["applications"])
    c[1].metric(
        "Response rate", pct(k["response_rate"]), f"{k['replied']} replied", delta_color="off"
    )
    c[2].metric(
        "Interview rate",
        pct(k["interview_rate"]),
        f"{k['interviewed']} interviewed",
        delta_color="off",
    )
    c[3].metric("Offers", k["offers"])
    c[4].metric(
        "Median days to reply",
        "–" if k["median_days_to_reply"] is None else f"{k['median_days_to_reply']:.0f}",
    )
    c[5].metric("Ghost rate", pct(k["ghost_rate"]), f"{k['ghosted']} ghosted", delta_color="off")
    st.caption(
        f"{k['active']} active · {k['stale']} need a follow-up · "
        f"{k['saved_only']} saved, not applied. Rates exclude saved-only applications."
    )
    w = m.weekly(summary)
    if len(w):
        fig = go.Figure()
        fig.add_bar(x=w["week"], y=w["applications"], name="Applications sent")
        fig.add_scatter(x=w["week"], y=w["replies"], name="Replies received", mode="lines+markers")
        fig.update_layout(
            title="Weekly activity", height=340, legend_orientation="h", margin=dict(t=50, b=10)
        )
        st.plotly_chart(fig, width="stretch")

with tabs["Pipeline"]:
    left, right = st.columns(2)
    f = m.funnel(summary)
    with left:
        fig = go.Figure(go.Funnel(y=f["label"], x=f["count"], textinfo="value+percent initial"))
        fig.update_layout(
            title="Funnel (highest stage reached)", height=360, margin=dict(t=50, b=10)
        )
        st.plotly_chart(fig, width="stretch")
    with right:
        ttr = m.time_to_reply(summary)
        if len(ttr):
            fig = px.strip(
                ttr,
                x="source",
                y="days_to_reply",
                hover_data=["company"],
                title="Days to first reply, by source",
            )
            fig.update_layout(height=360, margin=dict(t=50, b=10))
            st.plotly_chart(fig, width="stretch")
        else:
            st.info("No replies yet.")

    def rate_chart(df: pd.DataFrame, col: str, title: str):
        if df.empty:
            st.info("No data yet.")
            return
        d = df.copy()
        d["err_plus"] = d["ci_high"] - d["rate"]
        d["err_minus"] = d["rate"] - d["ci_low"]
        d["sample"] = d["small_sample"].map({True: "n < 5 (unreliable)", False: "n ≥ 5"})
        fig = px.bar(
            d,
            x=col,
            y="rate",
            error_y="err_plus",
            error_y_minus="err_minus",
            text="label",
            color="sample",
            title=title,
            color_discrete_map={"n < 5 (unreliable)": "#c7c7c7", "n ≥ 5": "#4c78a8"},
        )
        fig.update_layout(
            yaxis_tickformat=".0%",
            yaxis_range=[0, 1.05],
            height=360,
            margin=dict(t=50, b=10),
            legend_title=None,
        )
        st.plotly_chart(fig, width="stretch")

    left, right = st.columns(2)
    with left:
        rate_chart(m.rate_by(summary, "source"), "source", "Response rate by source (95% CI)")
    with right:
        rate_chart(
            m.rate_by(summary, "resume_version"),
            "resume_version",
            "Response rate by resume version (95% CI)",
        )
    rate_chart(
        m.rate_by(summary, "source", outcome="interviewed"),
        "source",
        "Interview rate by source (95% CI)",
    )
    st.caption(
        "Small samples swing widely; grey bars have fewer than 5 applications. "
        "Sources aren't randomly assigned, so differences are correlational."
    )

with tabs["Follow-ups"]:
    if mode == "Real":
        st.subheader("Open reminders")
        rem_df = pd.read_sql(
            "SELECT r.id AS reminder, a.id AS application, a.company, a.role, "
            "r.rule_triggered AS rule, r.detail, r.last_sent_on, r.snoozed_until "
            "FROM reminders r JOIN applications a ON a.id = r.application_id "
            "WHERE r.status <> 'done' ORDER BY r.due_date",
            engine,
        )
        if len(rem_df):
            st.dataframe(rem_df, hide_index=True, width="stretch")
            st.caption(
                "Handle them in Telegram (/done_N, /snooze_N, /ghost_N) or with "
                "`jt done N`. They also appear in the morning digest."
            )
        else:
            st.success("No open reminders.")
    st.subheader(f"No activity for {stale_days}+ days")
    s = m.stale(summary)
    if len(s):
        st.dataframe(s, hide_index=True, width="stretch")
        st.caption(
            "Log a nudge with `jt event <id> followup_sent`. Automatic reminders arrive in Phase 4."
        )
    else:
        st.success("Nothing waiting on a follow-up.")
    st.subheader(f"Likely ghosted (no reply after {ghost_days}+ days)")
    g = m.likely_ghosted(summary)
    if len(g):
        st.dataframe(g, hide_index=True, width="stretch")
        st.caption("Close these with `jt event <id> ghosted` once you've given up.")
    else:
        st.info("None.")

with tabs["Discovery"]:
    d = m.discovery_summary(postings_df, m.summarize(apps_df, events_df, TODAY))
    if d["total"] == 0:
        st.info("No discovered postings yet. Run `jt discover`.")
    else:
        c = st.columns(5)
        c[0].metric("Postings seen", d["total"])
        c[1].metric("Passed filters", d["passed_filters"])
        c[2].metric("Sent to Telegram", d["notified"])
        c[3].metric("Applied", d["applied"])
        c[4].metric("Reached interview", d["interviewed"])
        left, right = st.columns(2)
        with left:
            bs = (
                d["by_status"]
                .reset_index()
                .melt(id_vars="source", var_name="status", value_name="postings")
            )
            fig = px.bar(bs, x="source", y="postings", color="status", title="Postings by source")
            fig.update_layout(height=340, margin=dict(t=50, b=10))
            st.plotly_chart(fig, width="stretch")
        with right:
            fr = d["filter_reasons"].reset_index()
            fr.columns = ["reason", "postings"]
            fig = px.bar(
                fr,
                x="postings",
                y="reason",
                orientation="h",
                title="Why postings were filtered out",
            )
            fig.update_layout(height=340, margin=dict(t=50, b=10), yaxis_title=None)
            st.plotly_chart(fig, width="stretch")
        left, right = st.columns(2)
        with left:
            top = d["by_company"].head(15).reset_index()
            top.columns = ["company", "postings"]
            fig = px.bar(
                top,
                x="postings",
                y="company",
                orientation="h",
                title="Matching postings by company (top 15)",
            )
            fig.update_layout(
                height=400, margin=dict(t=50, b=10), yaxis_title=None, yaxis_autorange="reversed"
            )
            st.plotly_chart(fig, width="stretch")
        with right:
            if len(d["scores"]):
                fig = px.histogram(d["scores"], nbins=20, title="Match score distribution")
                fig.update_layout(
                    height=400, margin=dict(t=50, b=10), showlegend=False, xaxis_title="score"
                )
                st.plotly_chart(fig, width="stretch")
        rate_chart(
            d["origin_rates"], "origin", "Response rate: discovered by the bot vs found yourself"
        )

        st.subheader("Open matches")
        open_p = postings_df[postings_df["status"].isin(["new", "notified"])].sort_values(
            "score", ascending=False
        )
        if mode == "Real" and len(open_p):
            from jobtracker.db import session_scope
            from jobtracker.services import discovery as disc_service
            from jobtracker.services.ingest import DuplicateApplicationError

            for p in open_p.head(25).itertuples(index=False):
                cols = st.columns([6, 1, 1])
                link = f"[{p.title}]({p.url})" if p.url else p.title
                cols[0].markdown(
                    f"**{p.score:.0f}** · {link} · {p.company} · {p.location or ''}"
                    + (f"  \n<small>{p.score_reason}</small>" if p.score_reason else ""),
                    unsafe_allow_html=True,
                )
                if cols[1].button("Apply", key=f"apply-{p.id}"):
                    try:
                        with session_scope() as s:
                            disc_service.apply_to_posting(s, int(p.id))
                        st.toast(f"Logged application: {p.company}")
                    except DuplicateApplicationError as exc:
                        st.toast(str(exc))
                    clear_caches()
                    st.rerun()
                if cols[2].button("Dismiss", key=f"dismiss-{p.id}"):
                    with session_scope() as s:
                        disc_service.dismiss_posting(s, int(p.id))
                    clear_caches()
                    st.rerun()
        else:
            st.dataframe(
                open_p[["score", "title", "company", "location", "source", "status"]].head(25),
                hide_index=True,
                width="stretch",
            )

with tabs["Skills gap"]:
    c1, c2, c3 = st.columns([2, 2, 1])
    role = c1.selectbox("Role", ["All roles", *ROLE_ORDER])
    min_score = c2.slider("Minimum match score", 0, 90, 0, step=5)
    include_soft = c3.checkbox("Soft skills", value=False)
    role_arg = None if role == "All roles" else role
    score_arg = min_score or None
    if mode == "Real":
        try:
            report, cv, covered, warns = skills_report_real(role_arg, score_arg)
        except Exception as exc:
            st.error(f"Skills report unavailable: {exc}")
            report, cv, covered, warns = None, [], [], []
    else:
        report, cv, covered, warns = skills_report_demo(role_arg, score_arg)
    for wmsg in warns:
        st.warning(wmsg)
    if report is None or report.postings == 0:
        st.info("No postings with extracted skills yet. Run `jt skills --backfill`.")
    else:
        st.caption(
            f"{report.postings} matched postings ({report.postings_with_description} with full "
            f"descriptions; title-only postings count 30%). Each company's postings are "
            "down-weighted so one employer can't dominate. Skills in fewer than "
            f"{skills_gap.MIN_POSTINGS} postings are hidden."
        )
        missing = report.missing(include_soft=include_soft, top=20)
        left, right = st.columns([3, 2])
        with left:
            if missing:
                df = pd.DataFrame([r.as_dict() for r in missing])
                df["unspecified"] = df["postings"] - df["required"] - df["nice_to_have"]
                long = df.melt(
                    id_vars=["skill", "share", "postings"],
                    value_vars=["required", "nice_to_have", "unspecified"],
                    var_name="importance",
                    value_name="mentions",
                )
                fig = px.bar(
                    long,
                    x="mentions",
                    y="skill",
                    color="importance",
                    orientation="h",
                    title="Most-requested skills missing from your CV",
                    hover_data=["share", "postings"],
                    color_discrete_map={
                        "required": "#d62728",
                        "nice_to_have": "#ff9896",
                        "unspecified": "#c7c7c7",
                    },
                )
                fig.update_layout(
                    height=560,
                    yaxis_autorange="reversed",
                    yaxis_title=None,
                    margin=dict(t=50, b=10),
                    legend_orientation="h",
                )
                st.plotly_chart(fig, width="stretch")
            else:
                st.success("No gaps above the minimum sample.")
        with right:
            strengths = report.strengths(top=12)
            if strengths:
                sdf = pd.DataFrame([r.as_dict() for r in strengths])
                fig = px.bar(
                    sdf,
                    x="share",
                    y="skill",
                    orientation="h",
                    title="In demand and on your CV (emphasise these)",
                )
                fig.update_layout(
                    height=560,
                    yaxis_autorange="reversed",
                    yaxis_title=None,
                    xaxis_tickformat=".0%",
                    margin=dict(t=50, b=10),
                )
                st.plotly_chart(fig, width="stretch")
        if missing and role_arg is None:
            heat = skills_gap.role_heatmap(report, [r.skill for r in missing[:15]])
            hdf = pd.DataFrame(heat).T.reindex(columns=ROLE_ORDER).fillna(0)
            fig = px.imshow(
                hdf,
                text_auto=True,
                aspect="auto",
                color_continuous_scale="Reds",
                title="Missing skills by target role (postings)",
            )
            fig.update_layout(height=480, margin=dict(t=50, b=10))
            st.plotly_chart(fig, width="stretch")
        with st.expander("Details and example postings"):
            st.dataframe(
                pd.DataFrame([r.as_dict() for r in report.missing(include_soft=include_soft)])[
                    [
                        "skill",
                        "status",
                        "category_label",
                        "postings",
                        "share",
                        "required",
                        "nice_to_have",
                        "examples",
                    ]
                ]
                if missing
                else pd.DataFrame(),
                hide_index=True,
                width="stretch",
            )
        add_rows = report.add_to_cv() + report.listed_only()
        if add_rows:
            st.subheader("You have these, but your CV doesn't show them")
            st.dataframe(
                pd.DataFrame([r.as_dict() for r in add_rows])[
                    ["skill", "status", "share", "postings", "detail", "bullet"]
                ],
                hide_index=True,
                width="stretch",
            )
            st.caption(
                "listed_only = in your skills list but no experience bullet proves it. "
                "Answer the weekly Telegram question or use `jt evidence` to add more."
            )
        with st.expander(f"Skills read from the CV ({len(cv)})"):
            st.write(", ".join(cv))
            if covered:
                st.caption(
                    "Also treated as covered (close match to a CV skill): " + ", ".join(covered)
                )

if "Log" in tabs:
    with tabs["Log"]:
        from jobtracker.db import session_scope
        from jobtracker.services import ingest
        from jobtracker.stages import EventType, Source

        left, right = st.columns(2)
        with left, st.form("quick_add", clear_on_submit=True):
            st.subheader("Quick add")
            company = st.text_input("Company")
            role_in = st.text_input("Role")
            c = st.columns(2)
            source = c[0].selectbox("Source", [s.value for s in Source], index=1)
            resume = c[1].text_input("Resume version", placeholder="v2")
            c = st.columns(2)
            applied_on = c[0].date_input("Applied on", value=TODAY)
            location = c[1].text_input("Location", value="Singapore")
            url = st.text_input("Job URL")
            notes = st.text_input("Notes")
            saved = st.checkbox("Saved only (not applied yet)")
            if st.form_submit_button("Add application", type="primary"):
                if not company.strip() or not role_in.strip():
                    st.error("Company and role are required.")
                else:
                    try:
                        with session_scope() as s:
                            a = ingest.quick_add(
                                s,
                                company=company,
                                role=role_in,
                                source=source,
                                resume_version=resume or None,
                                applied_date=applied_on,
                                location=location or None,
                                job_url=url or None,
                                notes=notes or None,
                                initial_event=EventType.saved if saved else EventType.applied,
                            )
                            st.success(f"Added #{a.id}: {a.company} / {a.role}")
                        clear_caches()
                    except ingest.DuplicateApplicationError as exc:
                        st.warning(str(exc))
        with right, st.form("add_event", clear_on_submit=True):
            st.subheader("Log a stage change")
            options = {
                f"#{a.id} {a.company} / {a.role} [{a.current_stage}]": int(a.id)
                for a in apps_df.sort_values("id", ascending=False).itertuples()
            }
            choice = st.selectbox("Application", list(options) or ["(none yet)"])
            etype = st.selectbox("Event", [e.value for e in EventType], index=2)
            on = st.date_input("Date", value=TODAY, key="event_date")
            enotes = st.text_input("Notes", key="event_notes")
            if st.form_submit_button("Log event", type="primary") and options:
                with session_scope() as s:
                    ev = ingest.add_event(s, options[choice], etype, on, enotes or None)
                    st.success(f"Logged {ev.event_type} on {ev.event_date}")
                clear_caches()
