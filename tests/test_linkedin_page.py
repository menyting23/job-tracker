from pathlib import Path

import httpx
import pytest

from jobtracker.config import Settings
from jobtracker.fetchers import linkedin_page
from jobtracker.models import JobPosting
from jobtracker.services import discovery

PAGE = (Path(__file__).parent / "fixtures" / "linkedin_job_page.html").read_text()


def test_parse_page():
    page = linkedin_page.parse_page(PAGE)
    assert "batch and streaming data pipelines" in page.description
    assert "Apache Spark" in page.description
    assert page.seniority == "Entry level"
    assert page.employment_type == "Full-time"


def test_parse_page_without_description():
    assert linkedin_page.parse_page("<html><body>nothing</body></html>") is None


def _client(handler) -> httpx.Client:
    return httpx.Client(transport=httpx.MockTransport(handler))


def _settings(**kw) -> Settings:
    base = dict(linkedin_descriptions=True, linkedin_desc_delay=0.0, linkedin_desc_max=20)
    base.update(kw)
    return Settings(_env_file=None, **base)


def _posting(session, i, status="new", **kw) -> JobPosting:
    p = JobPosting(
        source="linkedin_email",
        external_id=str(1000 + i),
        company="Example",
        title=f"Data Engineer {i}",
        location="Singapore",
        url=f"https://www.linkedin.com/jobs/view/{1000 + i}/",
        status=status,
        description_status=kw.pop("description_status", "pending"),
        description_attempts=kw.pop("description_attempts", 0),
        **kw,
    )
    session.add(p)
    session.flush()
    return p


@pytest.fixture(autouse=True)
def no_sleep(monkeypatch):
    monkeypatch.setattr(linkedin_page, "polite_sleep", lambda *a, **k: None)


def test_fetch_success(session):
    p = _posting(session, 1)
    report = discovery.DiscoveryReport()
    got = discovery.fetch_descriptions(
        session, _settings(), {}, report, client=_client(lambda r: httpx.Response(200, text=PAGE))
    )
    assert got == [p]
    assert p.description_status == "fetched" and "Airflow" in p.description
    assert report.descriptions_fetched == 1 and report.descriptions_pending == 0


def test_disabled_does_nothing(session):
    _posting(session, 1)
    report = discovery.DiscoveryReport()
    calls = []
    client = _client(lambda r: calls.append(r) or httpx.Response(200, text=PAGE))
    out = discovery.fetch_descriptions(
        session, _settings(linkedin_descriptions=False), {}, report, client=client
    )
    assert out == [] and calls == []


def test_two_429s_stop_the_batch(session):
    ps = [_posting(session, i) for i in range(5)]
    calls = []

    def handler(r):
        calls.append(r)
        return httpx.Response(429)

    report = discovery.DiscoveryReport()
    discovery.fetch_descriptions(session, _settings(), {}, report, client=_client(handler))
    assert len(calls) == 2
    assert report.descriptions_blocked == 2
    assert [p.description_attempts for p in ps] == [1, 1, 0, 0, 0]
    assert any("rate limited" in w for w in report.warnings)


def test_attempts_cap_marks_failed(session):
    p = _posting(session, 1, description_attempts=2)
    discovery.fetch_descriptions(
        session,
        _settings(),
        {},
        discovery.DiscoveryReport(),
        client=_client(lambda r: httpx.Response(404)),
    )
    assert p.description_status == "failed" and p.description_attempts == 3
    # failed postings are not retried by the daily run
    calls = []
    discovery.fetch_descriptions(
        session,
        _settings(),
        {},
        discovery.DiscoveryReport(),
        client=_client(lambda r: calls.append(r) or httpx.Response(200, text=PAGE)),
    )
    assert calls == []


def test_filtered_and_other_sources_skipped(session):
    _posting(session, 1, status="filtered")
    session.add(
        JobPosting(source="greenhouse", external_id="9", company="X", title="DE", status="new")
    )
    session.flush()
    calls = []
    discovery.fetch_descriptions(
        session,
        _settings(),
        {},
        discovery.DiscoveryReport(),
        client=_client(lambda r: calls.append(r) or httpx.Response(200, text=PAGE)),
    )
    assert calls == []


def test_director_level_from_linkedin_is_filtered(session):
    p = _posting(session, 1)
    page = PAGE.replace("Entry level", "Director")
    discovery.fetch_descriptions(
        session,
        _settings(),
        {},
        discovery.DiscoveryReport(),
        client=_client(lambda r: httpx.Response(200, text=page)),
    )
    assert p.status == "filtered" and p.filter_reason == "seniority:linkedin_director"


def test_notified_posting_gets_description_but_stays_notified(session):
    p = _posting(session, 1, status="notified")
    discovery.fetch_descriptions(
        session,
        _settings(),
        {},
        discovery.DiscoveryReport(),
        client=_client(lambda r: httpx.Response(200, text=PAGE)),
    )
    assert p.status == "notified" and p.description_status == "fetched"


def test_companies_yaml_flag_used_when_env_unset():
    s = Settings(_env_file=None, linkedin_descriptions=None)
    assert discovery.descriptions_enabled(s, {"linkedin_descriptions": True})
    assert not discovery.descriptions_enabled(s, {})


def test_pipeline_embeds_with_fetched_description(session, profile, monkeypatch):
    import numpy as np

    from jobtracker.fetchers.base import RawPosting

    seen_texts = []

    def fake_embed(texts):
        seen_texts.extend(texts)
        v = np.zeros((len(texts), 384), dtype=np.float32)
        v[:, 0] = 1
        return v

    monkeypatch.setattr(discovery, "embed", fake_embed)
    monkeypatch.setattr(discovery, "embed_profile", lambda cv, prefs: np.eye(384)[0])
    monkeypatch.setattr(
        linkedin_page, "fetch_page", lambda job_id, client: linkedin_page.parse_page(PAGE)
    )
    raw = [
        RawPosting(
            source="linkedin_email",
            external_id="555",
            company="Example",
            title="Data Engineer",
            location="Singapore",
            url="https://www.linkedin.com/jobs/view/555/",
        )
    ]
    report = discovery.run_discovery(
        session,
        settings=_settings(llm_api_key=None),
        profile=profile,
        companies={},
        raw=raw,
        send=False,
    )
    p = session.query(JobPosting).filter_by(external_id="555").one()
    assert p.description_status == "fetched"
    assert report.descriptions_fetched == 1
    assert any("Apache Spark" in t for t in seen_texts)  # embedded with the description
