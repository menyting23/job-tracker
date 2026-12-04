import pytest

from jobtracker.matching import (
    build_rerank_prompt,
    combine,
    detect_job_type,
    embedding_score,
    hard_filter,
    parse_rerank_response,
)


@pytest.mark.parametrize(
    ("title", "location", "passed", "reason"),
    [
        ("Machine Learning Engineer", "Singapore", True, None),
        ("Data Scientist - (Singapore Based)", "", True, None),  # location in title
        ("Junior Data Analyst", "Bangkok, Thailand", True, None),  # early career is wanted
        ("Associate Data Engineer", "Singapore", True, None),
        ("Software Engineer", "Remote - APAC", True, None),
        ("Software Engineer", "Remote - United States", False, "location_mismatch"),
        ("Software Engineer", "Remote - Asia or United States", False, "remote_region_excluded"),
        ("Accountant", "Singapore", False, "role_mismatch"),
        ("Data Engineer", "Tokyo, Japan", False, "location_mismatch"),
        ("Senior Data Analyst", "Singapore", False, "seniority:senior"),
        ("Lead Data Scientist", "Singapore", False, "seniority:lead"),
        ("Principal Data Scientist", "Singapore", False, "seniority:principal"),
        ("Senior Product Manager, AI", "Singapore", False, "excluded_title:product manager"),
        ("AI Sales Lead", "Singapore", False, "excluded_title:sales"),
    ],
)
def test_hard_filter(prefs, title, location, passed, reason):
    r = hard_filter(title, location, prefs)
    assert r.passed is passed
    if reason:
        assert r.reason == reason


def test_internships_exempt_from_seniority(prefs):
    # "Lead" would normally be excluded for full-time roles
    r = hard_filter("Machine Learning Intern, Lead Generation team", "Singapore", prefs)
    assert r.passed and r.job_type == "internship"


def test_job_type_not_wanted(prefs):
    prefs.job_types = ["full_time"]
    r = hard_filter("Data Analyst Intern", "Singapore", prefs)
    assert not r.passed and r.reason == "job_type_internship"


def test_highest_weight_role_wins(prefs):
    r = hard_filter("Data Engineer, Machine Learning Platform", "Singapore", prefs)
    assert r.role.name == "AI/ML Engineer"


def test_keyword_word_boundaries(prefs):
    # "ai" must not match inside "maintenance" / "chair"
    assert hard_filter("Maintenance Chair", "Singapore", prefs).reason == "role_mismatch"


@pytest.mark.parametrize(
    ("title", "expected"),
    [
        ("Data Intern", "internship"),
        ("[Cooperative Internship 2027] Data", "internship"),
        ("Data Analyst (Contract)", "contract"),
        ("Part-time Data Analyst", "part_time"),
        ("Data Analyst", "full_time"),
    ],
)
def test_detect_job_type(title, expected):
    assert detect_job_type(title) == expected


def test_scoring(prefs):
    assert embedding_score(0.5) == 0
    assert embedding_score(0.9) == 100
    assert embedding_score(0.7) == pytest.approx(50)
    sg, bkk = prefs.locations[0], prefs.locations[2]
    ml, de = prefs.roles[0], prefs.roles[2]
    assert combine(80, ml, sg, 1.0) == 80
    assert combine(80, de, bkk, 1.0) == pytest.approx(42.0)
    assert combine(95, ml, sg, 1.1) == 100  # capped


def test_parse_rerank_response():
    content = (
        '```json\n{"results": [{"id": 3, "score": 88, "reason": "Strong ML fit"},'
        '{"id": "4", "score": 150, "reason": "x"}, {"bad": 1}]}\n```'
    )
    out = parse_rerank_response(content)
    assert out == {3: (88.0, "Strong ML fit"), 4: (100.0, "x")}


def test_rerank_prompt_contains_jobs(prefs):
    prompt = build_rerank_prompt(
        "my cv",
        prefs,
        [{"id": 7, "title": "ML Engineer", "company": "A", "location": "SG", "description": "d"}],
    )
    assert "id=7" in prompt and "my cv" in prompt and "AI/ML Engineer" in prompt
    assert "TARGET LEVEL: early to mid career" in prompt


@pytest.mark.parametrize(
    ("location", "expected"),
    [
        ("Remote - APAC", "Remote (APAC)"),
        ("Remote, Asia Pacific", "Remote (APAC)"),
        ("Remote", None),  # plain remote is usually US-only
        ("Remote - Germany", None),
        ("Singapore; Remote", "Singapore"),
    ],
)
def test_remote_requires_region(prefs, location, expected):
    from jobtracker.matching import match_location

    loc = match_location(location, prefs)
    assert (loc.name if loc else None) == expected
