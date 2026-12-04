from datetime import UTC, datetime

import pytest

from jobtracker.analytics import skills_gap
from jobtracker.config import Settings
from jobtracker.models import JobPosting
from jobtracker.services import skills


@pytest.mark.parametrize(
    ("alias", "canon"),
    [
        ("k8s", "Kubernetes"),
        ("sklearn", "scikit-learn"),
        ("Google Cloud", "GCP"),
        ("pyspark", "Apache Spark"),
        ("PyTorch", "PyTorch"),
        ("Postgres", "PostgreSQL"),
        ("AWS/GCP", "AWS"),
        ("Some New Tool", "Some New Tool"),
    ],
)
def test_canonical(alias, canon):
    assert skills.canonical(alias) == canon


def test_keyword_skills_word_boundaries():
    text = "We use Apache Spark, Airflow and dbt on GCP. Python and SQL required. Node.js nice."
    found = skills.keyword_skills(text)
    assert {"Apache Spark", "Airflow", "dbt", "GCP", "Python", "SQL", "JavaScript"} <= set(found)
    # 'excel' as a verb, 'spring' as a season, 'rest' as a word: not skills
    assert skills.keyword_skills("You will excel this spring and rest well") == []
    # Java must not match inside JavaScript
    assert "Java" not in skills.keyword_skills("JavaScript developer")


def test_parse_extract_response_canonicalises_and_drops_company():
    content = """```json
    {"results": [
      {"id": 1, "skills": [
         {"skill": "k8s", "importance": "required"},
         {"skill": "Kubernetes", "importance": "required"},
         {"skill": "Snowflake", "importance": "required"},
         {"skill": "Ray serve", "importance": "weird"}]},
      {"id": "x", "skills": []}
    ]}
    ```"""
    out = skills.parse_extract_response(content, {1: "Snowflake"})
    assert out == {
        1: [
            {"skill": "Kubernetes", "importance": "required", "method": "llm"},
            {"skill": "Ray", "importance": "unspecified", "method": "llm"},
        ]
    }


def _p(session, i, title, desc=None, status="new", company="Acme", role="Data Engineer"):
    p = JobPosting(
        source="greenhouse",
        external_id=str(i),
        company=company,
        title=title,
        description=desc,
        status=status,
        matched_role=role,
        score=60,
    )
    session.add(p)
    session.flush()
    return p


LONG = "Build pipelines with Apache Spark and Airflow. Strong Python and SQL. " * 5


def test_extract_falls_back_to_keywords_when_llm_fails(session, monkeypatch):
    def boom(*a, **k):
        raise TimeoutError("down")

    monkeypatch.setattr(skills, "llm_extract", boom)
    a = _p(session, 1, "Data Engineer", LONG)
    b = _p(session, 2, "Machine Learning Engineer (PyTorch)")  # title only
    warnings = []
    n = skills.extract_posting_skills(
        session, [a, b], Settings(_env_file=None, llm_api_key="k"), warnings
    )
    assert n == 2
    assert {s["skill"] for s in a.skills} >= {"Apache Spark", "Airflow", "Python", "SQL"}
    assert all(s["method"] == "keyword" for s in a.skills)
    assert {s["skill"] for s in b.skills} == {"Machine Learning", "PyTorch"}
    assert all(s["method"] == "title" for s in b.skills)
    assert any("down" in w for w in warnings)


def test_extract_uses_llm_in_batches(session, monkeypatch):
    calls = []

    def fake(payload, settings):
        calls.append(len(payload))
        return {
            p["id"]: [{"skill": "Kafka", "importance": "required", "method": "llm"}]
            for p in payload
        }

    monkeypatch.setattr(skills, "llm_extract", fake)
    ps = [_p(session, i, f"DE {i}", LONG) for i in range(7)]
    skills.extract_posting_skills(session, ps, Settings(_env_file=None, llm_api_key="k"), [])
    assert calls == [3, 3, 1]
    assert ps[0].skills[0]["skill"] == "Kafka"


def test_postings_needing_skills(session):
    done = _p(session, 1, "DE", LONG)
    done.skills, done.skills_extracted_at = [], datetime(2026, 12, 1, tzinfo=UTC)
    todo = _p(session, 2, "DE 2", LONG)
    _p(session, 3, "Accountant", LONG, status="filtered", role=None)
    refetched = _p(session, 4, "DE 4", LONG)
    refetched.skills_extracted_at = datetime(2026, 12, 1, tzinfo=UTC)
    refetched.description_fetched_at = datetime(2026, 12, 2, tzinfo=UTC)
    session.flush()
    ids = {p.id for p in skills.postings_needing_skills(session)}
    assert ids == {todo.id, refetched.id}


def test_cv_skills_cached(session, monkeypatch):
    calls = []
    monkeypatch.setattr(
        skills, "extract_cv_skills", lambda cv, s, w: calls.append(1) or ["Python", "SQL"]
    )
    st = Settings(_env_file=None)
    assert skills.get_cv_skills(session, "my cv", st, []) == ["Python", "SQL"]
    assert skills.get_cv_skills(session, "my cv", st, []) == ["Python", "SQL"]
    assert len(calls) == 1
    skills.get_cv_skills(session, "my new cv", st, [])
    assert len(calls) == 2


# ---------------------------------------------------------------- gap report


def _post(i, sk, role="Data Engineer", desc=True, score=60):
    return {
        "id": i,
        "title": f"Job {i}",
        "company": "C",
        "matched_role": role,
        "score": score,
        "has_description": desc,
        "skills": [{"skill": s, "importance": imp} for s, imp in sk],
    }


POSTS = [
    _post(1, [("Kubernetes", "required"), ("Python", "required")]),
    _post(2, [("Kubernetes", "nice_to_have"), ("Python", "required"), ("Go", "required")]),
    _post(3, [("Kubernetes", "required"), ("Python", "required")], role="Software Engineer"),
    _post(4, [("Go", "required"), ("Kubernetes", "unspecified")], desc=False),
    _post(5, [("Go", "required")], desc=False),
    _post(6, [("Communication", "required")] * 1),
    _post(7, [("Communication", "required")]),
    _post(8, [("Communication", "required")]),
]


def test_gap_report_missing_and_strengths():
    r = skills_gap.build_report(POSTS, cv_skills=["python"])
    missing = [x.skill for x in r.missing()]
    assert missing == ["Kubernetes", "Go"]  # soft skills hidden, Python is had
    k8s = next(x for x in r.rows if x.skill == "Kubernetes")
    assert (k8s.postings, k8s.required, k8s.nice_to_have) == (4, 2, 1)
    assert k8s.by_role == {"Data Engineer": 3, "Software Engineer": 1}
    assert [x.skill for x in r.strengths()] == ["Python"]
    assert "Communication" in [x.skill for x in r.missing(include_soft=True)]


def test_title_only_postings_weigh_less():
    r = skills_gap.build_report(POSTS, cv_skills=[])
    go = next(x for x in r.rows if x.skill == "Go")
    k8s = next(x for x in r.rows if x.skill == "Kubernetes")
    assert go.postings == 3 and k8s.postings == 4
    assert go.share < 0.5 * k8s.share + 0.1  # 2 of Go's 3 postings are title-only


def test_min_postings_and_filters():
    r = skills_gap.build_report(POSTS, cv_skills=[], role="Software Engineer")
    assert r.postings == 1 and r.missing() == []  # below MIN_POSTINGS
    assert skills_gap.build_report(POSTS, [], min_score=70).postings == 0


def test_fuzzy_covered_counts_as_have():
    r = skills_gap.build_report(POSTS, cv_skills=["python"], covered={"Kubernetes"})
    assert [x.skill for x in r.missing()] == ["Go"]


def test_weekly_message_and_deltas():
    r = skills_gap.build_report(POSTS, cv_skills=["python"])
    first = skills_gap.format_weekly(r)
    assert "Kubernetes" in first and "pts" not in first and "Python" in first
    prev = {"missing": {"Kubernetes": 0.1}}
    msg = skills_gap.format_weekly(r, prev)
    assert "pts)" in msg and "(new)" in msg  # Go is new vs previous
    d = skills_gap.deltas(r.snapshot(), prev)
    assert d["Go"] is None and d["Kubernetes"] > 0


def test_canonical_handles_kebab_case():
    assert skills.canonical("gitlab-ci") == "GitLab CI"
    assert skills.canonical("machine-learning") == "Machine Learning"
    assert skills.canonical("model-deployment") == "MLOps"
    assert skills.canonical("workshop-facilitation") == "Workshop facilitation"
    assert skills.canonical("IncidentResponse") == "Incident Response"
    assert skills.canonical("PyTorch") == "PyTorch"


def test_company_name_alias_dropped():
    out = skills._drop_company(
        [{"skill": "Observability"}, {"skill": "Python"}], "Datadog"
    )  # "datadog" is an Observability alias
    assert out == [{"skill": "Python"}]


def test_cv_implications():
    assert {"Git", "CI/CD"} <= skills.expand_implied({"GitLab CI"})


def test_rate_limit_retry_waits_then_succeeds():
    waits, calls = [], []

    class RL(Exception):
        status_code = 429

    def fn():
        calls.append(1)
        if len(calls) < 3:
            raise RL("Rate limit reached ... Please try again in 18.24s.")
        return "ok"

    assert skills._with_rate_limit_retry(fn, sleep=waits.append) == "ok"
    assert waits == [pytest.approx(19.24), pytest.approx(19.24)]
    with pytest.raises(ValueError):
        skills._with_rate_limit_retry(lambda: (_ for _ in ()).throw(ValueError("x")))


def test_big_company_does_not_dominate():
    many = [_post(i, [("Rust", "required")]) for i in range(9)]
    for p in many:
        p["company"] = "BigCo"
    others = [{**_post(100 + i, [("Go", "required")]), "company": f"Co{i}"} for i in range(3)]
    r = skills_gap.build_report(many + others, cv_skills=[])
    rust = next(x for x in r.rows if x.skill == "Rust")
    go = next(x for x in r.rows if x.skill == "Go")
    assert rust.postings == 9 and go.postings == 3
    assert rust.share == pytest.approx(go.share)  # 9/sqrt(9) == 3 * 1/sqrt(1)
