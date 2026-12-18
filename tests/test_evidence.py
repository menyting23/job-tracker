from datetime import date

from sqlalchemy import text

from jobtracker.analytics import skills_gap
from jobtracker.models import JobPosting, SkillEvidence
from jobtracker.services import skills

TODAY = date(2026, 12, 21)

CV = """Jane Doe
EXPERIENCE
ACME  Data Engineer
- Built ETL pipelines in Python and SQL, deployed with GitLab CI.
SKILLS AND CERTIFICATIONS
- Skills: Python, SQL, Docker, Linux, PyTorch
"""


def cmd(session, body):
    return session.execute(text("SELECT jt_bot_command(:t, :d)"), {"t": body, "d": TODAY}).scalar()


def test_listed_only_skills():
    assert skills.listed_only_skills(CV) == {"Docker", "Linux", "PyTorch"}
    assert skills.listed_only_skills("no headings, Python and Docker") == set()


def _post(i, sk, company=None):
    return {"id": i, "title": f"Job {i}", "company": company or f"C{i}",
            "matched_role": "Data Engineer", "score": 60, "has_description": True,
            "skills": [{"skill": s, "importance": "required"} for s in sk]}  # fmt: skip


POSTS = [_post(i, ["Docker", "REST APIs", "Kubernetes", "Go", "Python"]) for i in range(4)]
EVIDENCE = {
    "rest apis": {"id": 1, "status": "have", "detail": "FastAPI at Acme", "bullet": "Built X"},
    "kubernetes": {"id": 2, "status": "partial", "detail": "kubectl"},
    "docker": {"id": 3, "status": "have", "detail": "Acme", "bullet": "Dockerised Y"},
}


def report():
    cv = ["Python", "Docker"]
    return skills_gap.build_report(POSTS, cv, evidence=EVIDENCE, proven={"Python"})


def test_statuses():
    r = report()
    st = {row.skill: row.status for row in r.rows}
    assert st == {"Docker": "listed_only", "REST APIs": "add_to_cv", "Kubernetes": "to_learn",
                  "Go": "unknown", "Python": "on_cv"}  # fmt: skip
    assert {x.skill for x in r.missing()} == {"Kubernetes", "Go"}  # 'have' isn't missing
    assert [x.skill for x in r.add_to_cv()] == ["REST APIs"]


def test_weekly_message_sections_and_question():
    r = report()
    q = r.unknown()
    q[0].evidence_id = 9
    msg = skills_gap.format_weekly(r, questions=q)
    assert "your CV doesn't show them" in msg and "Built X" in msg
    assert "no bullet proves them" in msg and "Dockerised Y" in msg
    assert "Real gaps to learn" in msg and "Kubernetes (some experience)" in msg
    assert "Have you used <b>Go</b>" in msg and "/have_9" in msg and "/nohave_9" in msg
    assert "In-demand skills you show" in msg and "Python" in msg


def test_ensure_questions_asks_once_a_week(session):
    r = report()
    picked = skills.ensure_questions(session, r, TODAY)
    assert [p.skill for p in picked] == ["Go"]
    row = session.query(SkillEvidence).filter_by(skill_key="go").one()
    assert (row.status, row.asked_on) == ("asked", TODAY)
    assert skills.ensure_questions(session, report(), TODAY) == []  # asked < 7 days ago


def test_bot_have_nohave_flow(session):
    session.add(SkillEvidence(skill_key="go", skill="Go", status="asked", asked_on=TODAY))
    session.flush()
    e = session.query(SkillEvidence).filter_by(skill_key="go").one()
    assert "Tell me where" in cmd(session, f"/have_{e.id}")  # details required
    assert "Saved: you have <b>Go</b>" in cmd(session, f"/have_{e.id} Wrote Go CLI tools at X")
    session.refresh(e)
    assert (e.status, e.detail, e.source) == ("have", "Wrote Go CLI tools at X", "telegram")
    assert "real gap" in cmd(session, f"/nohave_{e.id}")
    assert "some <b>Rust</b>" in cmd(session, "/some Rust | toy project")
    assert "Rust: partial (toy project)" in cmd(session, "/evidence")
    assert "not found" in cmd(session, "/nohave_99999")
    assert "Usage" in cmd(session, "/have")
    assert "/have_7" in cmd(session, "/help")


def test_load_evidence_canonicalises(session):
    session.add(SkillEvidence(skill_key="k8s", skill="k8s", status="partial"))
    session.flush()
    assert skills.load_evidence(session)["kubernetes"]["status"] == "partial"


def test_panel_brief(session):
    session.add(JobPosting(source="greenhouse", external_id="pb1", company="Acme",
                           title="Data Engineer", score=80, status="new",
                           description="Build pipelines. " * 60))  # fmt: skip
    session.flush()
    brief = skills.panel_brief(session, report(), "/cv.pdf")
    assert "Treat this as the job posting" in brief
    assert "**REST APIs**: FastAPI at Acme" in brief and "Suggested bullet: Built X" in brief
    assert "## Real gaps (do NOT claim these)" in brief and "Kubernetes (some experience" in brief
    assert "### Data Engineer, Acme" in brief and "/hiring-panel /cv.pdf" in brief
