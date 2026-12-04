"""Discovery pipeline: fetch -> dedupe -> filter -> score -> rerank -> notify."""

from __future__ import annotations

import logging
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass, field
from datetime import UTC, datetime

from sqlalchemy import func, select, tuple_
from sqlalchemy.orm import Session

from jobtracker.config import Settings, get_settings
from jobtracker.fetchers import ashby, greenhouse, lever, linkedin_email
from jobtracker.fetchers.base import RawPosting
from jobtracker.matching import (
    combine,
    embed,
    embed_profile,
    embedding_score,
    hard_filter,
    llm_rerank,
    posting_text,
)
from jobtracker.models import Application, JobPosting
from jobtracker.notify import telegram
from jobtracker.profile import Profile, load_companies, load_profile
from jobtracker.services.ingest import quick_add
from jobtracker.stages import Source

log = logging.getLogger(__name__)


@dataclass
class DiscoveryReport:
    fetched: int = 0
    new: int = 0
    duplicates: int = 0
    filtered: int = 0
    scored: int = 0
    reranked: int = 0
    llm_used: bool = False
    digest: list[JobPosting] = field(default_factory=list)
    sent_messages: int = 0
    warnings: list[str] = field(default_factory=list)
    filter_reasons: dict[str, int] = field(default_factory=dict)

    def summary(self) -> str:
        return (
            f"fetched={self.fetched} new={self.new} dup={self.duplicates} "
            f"filtered={self.filtered} scored={self.scored} reranked={self.reranked} "
            f"llm={'yes' if self.llm_used else 'no'} digest={len(self.digest)} "
            f"sent_msgs={self.sent_messages}"
        )


# ---------------------------------------------------------------- fetch


ATS_FETCHERS = {"greenhouse": greenhouse, "lever": lever, "ashby": ashby}


def fetch_all(settings: Settings, companies: dict, report: DiscoveryReport) -> list[RawPosting]:
    raw: list[RawPosting] = []
    jobs = [(ats, entry) for ats in ATS_FETCHERS for entry in companies.get(ats, []) or []]

    def _one(ats: str, entry: dict) -> list[RawPosting]:
        name = entry.get("company", entry["slug"].title())
        return ATS_FETCHERS[ats].fetch(entry["slug"], name)

    with ThreadPoolExecutor(max_workers=8) as pool:
        futures = {pool.submit(_one, ats, e): (ats, e) for ats, e in jobs}
        for fut in as_completed(futures):
            ats, entry = futures[fut]
            try:
                got = fut.result()
                raw.extend(got)
                log.info("%s/%s: %d postings", ats, entry["slug"], len(got))
            except Exception as exc:  # one source failing must not kill the run
                report.warnings.append(f"{ats}/{entry.get('slug')}: {exc}")
    if settings.gmail_refresh_token:
        try:
            got = linkedin_email.fetch(settings)
            raw.extend(got)
            log.info("linkedin_email: %d postings", len(got))
        except Exception as exc:
            report.warnings.append(f"linkedin_email: {exc}")
    else:
        report.warnings.append("linkedin_email: skipped (Gmail not configured)")
    report.fetched = len(raw)
    return raw


def _norm(s: str) -> str:
    return " ".join(s.lower().split())


def upsert_postings(
    session: Session, raw: list[RawPosting], report: DiscoveryReport
) -> list[JobPosting]:
    """Insert unseen postings. Dedupe by (source, external_id), URL and company+title."""
    if not raw:
        return []
    keys = {(r.source, r.external_id) for r in raw}
    existing_keys = set(
        session.execute(
            select(JobPosting.source, JobPosting.external_id).where(
                tuple_(JobPosting.source, JobPosting.external_id).in_(list(keys))
            )
        ).all()
    )
    urls = [r.url for r in raw if r.url]
    existing_urls = set(
        session.scalars(select(JobPosting.url).where(JobPosting.url.in_(urls))).all()
    )
    existing_ct = {
        (_norm(c), _norm(t))
        for c, t in session.execute(select(JobPosting.company, JobPosting.title)).all()
    }
    created: list[JobPosting] = []
    for r in raw:
        ct = (_norm(r.company), _norm(r.title))
        if (
            (r.source, r.external_id) in existing_keys
            or r.url in existing_urls
            or ct in existing_ct
        ):
            report.duplicates += 1
            continue
        p = JobPosting(
            source=r.source,
            external_id=r.external_id,
            company=r.company[:200],
            title=r.title[:300],
            location=(r.location or "")[:300] or None,
            url=r.url,
            description=r.description,
            posted_at=r.posted_at,
            status="new",
        )
        session.add(p)
        created.append(p)
        existing_keys.add((r.source, r.external_id))
        if r.url:
            existing_urls.add(r.url)
        existing_ct.add(ct)
    session.flush()
    report.new = len(created)
    return created


# ---------------------------------------------------------------- scoring


def _boost(company: str, companies: dict) -> float:
    c = _norm(company)
    watch = [_norm(w) for w in companies.get("watchlist", [])]
    return (
        float(companies.get("watchlist_boost", 1.0))
        if any(w == c or w in c for w in watch)
        else 1.0
    )


def score_postings(
    session: Session,
    postings: list[JobPosting],
    profile: Profile,
    companies: dict,
    report: DiscoveryReport,
) -> None:
    passing = []
    for p in postings:
        fr = hard_filter(p.title, p.location, profile.prefs)
        if not fr.passed:
            p.status = "filtered"
            p.filter_reason = fr.reason
            p.score = None
            report.filtered += 1
            key = (fr.reason or "").split(":")[0]
            report.filter_reasons[key] = report.filter_reasons.get(key, 0) + 1
            continue
        p.status = "new" if p.status == "filtered" else p.status
        p.filter_reason = None
        p.matched_role = fr.role.name
        passing.append((p, fr))
    if not passing:
        return
    cv_vec = embed_profile(profile.cv_text, profile.prefs)
    vecs = embed([posting_text(p.title, p.company, p.location, p.description) for p, _ in passing])
    for (p, fr), vec in zip(passing, vecs, strict=True):
        sim = float(vec @ cv_vec)
        p.embedding = vec.tolist()
        p.score = combine(embedding_score(sim), fr.role, fr.location, _boost(p.company, companies))
        p.score_reason = f"Embedding match (similarity {sim:.2f}); {fr.location.name}"
        report.scored += 1
    session.flush()


def rerank_pool(
    session: Session,
    profile: Profile,
    companies: dict,
    settings: Settings,
    report: DiscoveryReport,
) -> None:
    if not settings.llm_api_key:
        report.warnings.append("llm: skipped (LLM_API_KEY not set), using embedding scores")
        return
    pool = session.scalars(
        select(JobPosting)
        .where(JobPosting.status == "new", JobPosting.score.is_not(None))
        .order_by(JobPosting.score.desc())
        .limit(settings.llm_top_k)
    ).all()
    if not pool:
        return
    payload = [
        {
            "id": p.id,
            "title": p.title,
            "company": p.company,
            "location": p.location,
            "description": p.description,
        }
        for p in pool
    ]
    try:
        results = llm_rerank(
            profile.cv_text,
            profile.prefs,
            payload,
            base_url=settings.llm_base_url,
            api_key=settings.llm_api_key,
            model=settings.llm_model,
        )
    except Exception as exc:
        report.warnings.append(f"llm: failed, falling back to embedding scores ({exc})")
        return
    for p in pool:
        if p.id not in results:
            continue
        llm_score, reason = results[p.id]
        fr = hard_filter(p.title, p.location, profile.prefs)
        if not fr.passed:
            continue
        p.score = combine(llm_score, fr.role, fr.location, _boost(p.company, companies))
        p.score_reason = reason
        report.reranked += 1
    report.llm_used = report.reranked > 0
    session.flush()


def rescore_existing(session: Session) -> list[JobPosting]:
    """Re-evaluate unsent postings (e.g. after editing preferences)."""
    return list(
        session.scalars(select(JobPosting).where(JobPosting.status.in_(["new", "filtered"]))).all()
    )


# ---------------------------------------------------------------- digest


def select_digest(session: Session, profile: Profile, limit: int) -> list[JobPosting]:
    return list(
        session.scalars(
            select(JobPosting)
            .where(
                JobPosting.status == "new",
                JobPosting.score.is_not(None),
                JobPosting.score >= profile.prefs.min_score,
            )
            .order_by(JobPosting.score.desc())
            .limit(limit)
        ).all()
    )


def send_digest(postings: list[JobPosting], settings: Settings, report: DiscoveryReport) -> None:
    if not postings:
        return
    if not (settings.telegram_bot_token and settings.telegram_chat_id):
        raise RuntimeError("Telegram not configured (TELEGRAM_BOT_TOKEN / TELEGRAM_CHAT_ID)")
    note = None if report.llm_used else "Scored by embeddings only (LLM rerank unavailable)"
    for msg in telegram.format_digest(postings, note):
        telegram.send_message(settings.telegram_bot_token, settings.telegram_chat_id, msg)
        report.sent_messages += 1
    now = datetime.now(UTC)
    for p in postings:
        p.status = "notified"
        p.notified_at = now


def run_discovery(
    session: Session,
    *,
    settings: Settings | None = None,
    profile: Profile | None = None,
    companies: dict | None = None,
    raw: list[RawPosting] | None = None,
    send: bool = True,
    rescore: bool = False,
) -> DiscoveryReport:
    settings = settings or get_settings()
    profile = profile or load_profile(settings)
    companies = companies if companies is not None else load_companies(settings)
    report = DiscoveryReport()

    if raw is None:
        raw = fetch_all(settings, companies, report)
    created = upsert_postings(session, raw, report)
    to_score = rescore_existing(session) if rescore else created
    score_postings(session, to_score, profile, companies, report)
    rerank_pool(session, profile, companies, settings, report)
    report.digest = select_digest(session, profile, settings.digest_size)
    if send:
        send_digest(report.digest, settings, report)
    session.flush()
    return report


# ---------------------------------------------------------------- actions


def apply_to_posting(session: Session, posting_id: int) -> Application:
    p = session.get(JobPosting, posting_id)
    if p is None:
        raise LookupError(f"Posting #{posting_id} not found")
    app = quick_add(
        session,
        company=p.company,
        role=p.title,
        source=Source.discovered,
        location=p.location,
        job_url=p.url,
        posting_id=p.id,
    )
    p.status = "applied"
    return app


def dismiss_posting(session: Session, posting_id: int) -> JobPosting:
    p = session.get(JobPosting, posting_id)
    if p is None:
        raise LookupError(f"Posting #{posting_id} not found")
    p.status = "dismissed"
    return p


def posting_stats(session: Session) -> dict[str, int]:
    rows = session.execute(
        select(JobPosting.status, func.count()).group_by(JobPosting.status)
    ).all()
    return {s: n for s, n in rows}
