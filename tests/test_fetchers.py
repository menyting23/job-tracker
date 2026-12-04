import base64
from pathlib import Path

from jobtracker.fetchers import greenhouse, linkedin_email

FIX = Path(__file__).parent / "fixtures"


def test_linkedin_plaintext():
    posts = linkedin_email.parse_plaintext((FIX / "linkedin_alert.txt").read_text())
    got = [(p.title, p.company, p.location, p.external_id) for p in posts]
    assert got == [
        ("Data Analyst", "Shopee", "Singapore", "4012345678"),
        ("Machine Learning Engineer, Ads", "Sea", "Singapore (Hybrid)", "4087654321"),
        ("Data Engineer", "Google", "Singapore", "4011112222"),
        ("Linux Software Engineer - Ubuntu (multiple roles)", "Canonical", "Bangkok", "4487879042"),
        ("Data Engineer (MSF)", "GovTech Singapore", "Singapore", "4497631223"),
    ]
    assert posts[0].url == "https://www.linkedin.com/jobs/view/4012345678/"  # tracking stripped
    assert all(p.source == "linkedin_email" for p in posts)


def test_linkedin_html():
    posts = linkedin_email.parse_html((FIX / "linkedin_alert.html").read_text())
    got = [(p.title, p.company, p.location) for p in posts]
    assert got == [
        ("Machine Learning Engineer", "Meta", "Singapore"),
        ("AI Engineer & Researcher", "Microsoft", "Remote"),
    ]


def test_parse_message_falls_back_to_html():
    html = (FIX / "linkedin_alert.html").read_text()
    assert len(linkedin_email.parse_message("no jobs here", html)) == 2


def test_extract_bodies_from_gmail_payload():
    enc = lambda s: base64.urlsafe_b64encode(s.encode()).decode().rstrip("=")  # noqa: E731
    msg = {
        "payload": {
            "mimeType": "multipart/alternative",
            "parts": [
                {"mimeType": "text/plain", "body": {"data": enc("plain body")}},
                {"mimeType": "text/html", "body": {"data": enc("<b>html</b>")}},
            ],
        }
    }
    assert linkedin_email.extract_bodies(msg) == ("plain body", "<b>html</b>")


def test_greenhouse_parse():
    payload = {
        "jobs": [
            {
                "id": 123,
                "title": " Data Scientist ",
                "absolute_url": "https://job-boards.greenhouse.io/agoda/jobs/123",
                "location": {"name": "Singapore"},
                "updated_at": "2026-11-20T10:00:00-05:00",
                "content": "&lt;p&gt;Build &lt;b&gt;ML&lt;/b&gt; models&lt;/p&gt;",
            }
        ]
    }
    [p] = greenhouse.parse_jobs(payload, "Agoda")
    assert (p.external_id, p.title, p.location, p.company) == (
        "123",
        "Data Scientist",
        "Singapore",
        "Agoda",
    )
    assert p.description == "Build ML models"
    assert p.posted_at.year == 2026


def test_lever_parse():
    from jobtracker.fetchers import lever

    payload = [
        {
            "id": "abc",
            "text": "Data Analyst",
            "hostedUrl": "https://jobs.lever.co/x/abc",
            "categories": {"location": "Singapore"},
            "workplaceType": "onsite",
            "descriptionPlain": "SQL and Python",
            "createdAt": 1781765419816,
        },
        {
            "id": "def",
            "text": "ML Engineer",
            "hostedUrl": "https://jobs.lever.co/x/def",
            "categories": {"allLocations": ["Singapore", "Jakarta"]},
            "workplaceType": "remote",
        },
    ]
    a, b = lever.parse_jobs(payload, "Ninja Van")
    assert (a.source, a.external_id, a.title, a.location) == (
        "lever",
        "abc",
        "Data Analyst",
        "Singapore",
    )
    assert a.posted_at.year == 2026 and a.description == "SQL and Python"
    assert b.location == "Remote - Singapore; Jakarta"


def test_ashby_parse():
    from jobtracker.fetchers import ashby

    payload = {
        "jobs": [
            {
                "id": "1",
                "title": "AI Engineer",
                "location": "Singapore",
                "secondaryLocations": [{"location": "Tokyo"}],
                "isRemote": False,
                "jobUrl": "https://jobs.ashbyhq.com/x/1",
                "descriptionPlain": "LLMs",
                "publishedAt": "2026-11-20T14:38:33.614+00:00",
                "isListed": True,
            },
            {"id": "2", "title": "SWE", "location": "APAC", "isRemote": True, "jobUrl": "u"},
            {"id": "3", "title": "Hidden", "location": "Singapore", "isListed": False},
        ]
    }
    a, b = ashby.parse_jobs(payload, "OpenAI")
    assert (a.source, a.title, a.location) == ("ashby", "AI Engineer", "Singapore; Tokyo")
    assert b.location == "Remote - APAC"
