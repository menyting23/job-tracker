import numpy as np
import pytest

from jobtracker.config import Settings
from jobtracker.fetchers.base import RawPosting
from jobtracker.models import JobPosting
from jobtracker.notify import telegram
from jobtracker.services import discovery

COMPANIES = {"greenhouse": [], "watchlist": ["Shopee"], "watchlist_boost": 1.1}


def _vec(sim: float) -> np.ndarray:
    """Unit vector whose dot product with e0 equals `sim`."""
    v = np.zeros(384, dtype=np.float32)
    v[0], v[1] = sim, np.sqrt(1 - sim**2)
    return v


@pytest.fixture(autouse=True)
def fake_embeddings(monkeypatch):
    """Deterministic embeddings: ML postings ~0.85 similar, others ~0.65."""
    monkeypatch.setattr(discovery, "embed_profile", lambda cv, prefs: _vec(1.0))

    def fake_embed(texts):
        return np.stack([_vec(0.85 if "machine learning" in t.lower() else 0.65) for t in texts])

    monkeypatch.setattr(discovery, "embed", fake_embed)


@pytest.fixture
def sent(monkeypatch):
    messages = []
    monkeypatch.setattr(telegram, "send_message", lambda tok, chat, text: messages.append(text))
    return messages


def settings(**kw) -> Settings:
    base = dict(telegram_bot_token="t", telegram_chat_id="c", llm_api_key=None, digest_size=10)
    base.update(kw)
    return Settings(_env_file=None, **base)


def raw(i, title, company="Agoda", location="Singapore", source="greenhouse"):
    return RawPosting(
        source=source,
        external_id=str(i),
        company=company,
        title=title,
        location=location,
        url=f"https://example.com/{source}/{i}",
    )


RAW = [
    raw(1, "Machine Learning Engineer"),
    raw(2, "Data Analyst"),
    raw(3, "Accountant"),  # role mismatch
    raw(4, "Data Engineer", location="Tokyo"),  # location mismatch
    raw(5, "Principal Data Scientist"),  # seniority
    raw(6, "Machine Learning Engineer", company="Shopee", source="linkedin_email"),
    raw(1, "Machine Learning Engineer"),  # exact dup within batch
    raw(9, "machine learning engineer", company="agoda", source="linkedin_email"),  # cross-src
]


def run(session, profile, **kw):
    return discovery.run_discovery(
        session,
        settings=kw.pop("settings", settings()),
        profile=profile,
        companies=COMPANIES,
        raw=kw.pop("raw", RAW),
        **kw,
    )


def test_pipeline_filters_scores_and_notifies(session, profile, sent):
    report = run(session, profile)
    assert report.fetched == 0  # raw injected, fetch skipped
    assert report.new == 6 and report.duplicates == 2
    assert report.filtered == 3
    assert report.filter_reasons == {"role_mismatch": 1, "location_mismatch": 1, "seniority": 1}
    assert report.scored == 3

    titles = [(p.company, p.title) for p in report.digest]
    # Shopee gets the watchlist boost so it ranks first; Data Analyst ~ 21 < min_score 40
    assert titles == [
        ("Shopee", "Machine Learning Engineer"),
        ("Agoda", "Machine Learning Engineer"),
    ]
    assert report.digest[0].score > report.digest[1].score
    assert len(sent) == 1 and "/apply_" in sent[0]
    assert all(p.status == "notified" for p in report.digest)
    assert "LLM rerank unavailable" in sent[0]


def test_second_run_sends_nothing_new(session, profile, sent):
    run(session, profile)
    report = run(session, profile)
    assert report.new == 0 and report.digest == []
    assert len(sent) == 1


def test_dry_run_does_not_send(session, profile, sent):
    report = run(session, profile, send=False)
    assert len(report.digest) == 2 and sent == []
    assert all(p.status == "new" for p in report.digest)


def test_missing_telegram_config_raises(session, profile):
    with pytest.raises(RuntimeError, match="Telegram not configured"):
        run(session, profile, settings=settings(telegram_chat_id=None))


def test_llm_rerank_used(session, profile, sent, monkeypatch):
    def fake_rerank(cv, prefs, postings, **kw):
        return {p["id"]: (90.0 if "Agoda" == p["company"] else 30.0, "LLM says") for p in postings}

    monkeypatch.setattr(discovery, "llm_rerank", fake_rerank)
    report = run(session, profile, settings=settings(llm_api_key="k"))
    assert report.llm_used and report.reranked == 3
    assert report.digest[0].company == "Agoda"
    assert report.digest[0].score_reason == "LLM says"
    assert "LLM rerank unavailable" not in sent[0]


def test_llm_failure_falls_back(session, profile, sent, monkeypatch):
    def boom(*a, **kw):
        raise TimeoutError("rate limited")

    monkeypatch.setattr(discovery, "llm_rerank", boom)
    report = run(session, profile, settings=settings(llm_api_key="k"))
    assert not report.llm_used
    assert any("rate limited" in w for w in report.warnings)
    assert len(report.digest) == 2


def test_rescore_after_preference_change(session, profile, sent):
    run(session, profile, send=False)
    profile.prefs.locations.append(
        type(profile.prefs.locations[0])(name="Tokyo", weight=1.0, patterns=["tokyo"])
    )
    report = run(session, profile, raw=[], rescore=True, send=False)
    tokyo = session.query(JobPosting).filter_by(location="Tokyo").one()
    assert tokyo.status == "new" and tokyo.score is not None
    assert report.scored >= 1


def test_apply_and_dismiss(session, profile, sent):
    report = run(session, profile)
    p = report.digest[0]
    app = discovery.apply_to_posting(session, p.id)
    assert app.source == "discovered" and app.posting_id == p.id
    assert app.current_stage == "applied" and p.status == "applied"
    q = report.digest[1]
    assert discovery.dismiss_posting(session, q.id).status == "dismissed"
    with pytest.raises(LookupError):
        discovery.apply_to_posting(session, 10**9)


def test_one_failing_source_does_not_kill_run(monkeypatch):
    from jobtracker.fetchers import greenhouse

    def boom(slug, company):
        raise ConnectionError("down")

    monkeypatch.setattr(greenhouse, "fetch", boom)
    report = discovery.DiscoveryReport()
    out = discovery.fetch_all(
        settings(), {"greenhouse": [{"slug": "agoda", "company": "Agoda"}]}, report
    )
    assert out == []
    assert any("greenhouse/agoda: down" in w for w in report.warnings)
    assert any("Gmail not configured" in w for w in report.warnings)


def test_digest_formatting_escapes_and_splits():
    p = JobPosting(
        id=1,
        title="Data <Analyst> & ML",
        company="A&B",
        location="SG",
        url="https://x/1",
        score=77.0,
        score_reason="good <fit>",
        matched_role="AI/ML Engineer",
    )
    [msg] = telegram.format_digest([p])
    assert "Data &lt;Analyst&gt; &amp; ML" in msg and "A&amp;B" in msg
    assert "/apply_1 " in msg and "/dismiss_1" in msg
    many = [p] * 40
    msgs = telegram.format_digest(many)
    assert len(msgs) > 1 and all(len(m) <= 4096 for m in msgs)
    assert telegram.format_digest([]) == []


def test_excluded_companies_are_filtered(session, profile, sent):
    companies = {**COMPANIES, "exclude_companies": ["Binance", "Bank", "Citi"]}
    batch = [
        raw(201, "Machine Learning Engineer", company="Binance"),
        raw(202, "Machine Learning Engineer", company="Bank of Singapore"),
        raw(203, "Machine Learning Engineer", company="Citizens Robotics"),  # not "Citi"
    ]
    report = discovery.run_discovery(
        session, settings=settings(), profile=profile, companies=companies, raw=batch
    )
    by_co = {
        p.company: p
        for p in session.query(JobPosting).filter(JobPosting.external_id.in_(["201", "202", "203"]))
    }
    assert by_co["Binance"].filter_reason == "excluded_company:Binance"
    assert by_co["Bank of Singapore"].status == "filtered"
    assert by_co["Citizens Robotics"].status != "filtered"
    assert report.filter_reasons["excluded_company"] == 2
