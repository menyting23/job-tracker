"""Generate synthetic demo data for the public dashboard.

    python scripts/make_demo_data.py

Writes data/demo_seed.csv (40 applications) and data/demo_discovery.json
(postings with skills + a synthetic CV skill list). Everything is fictional.
"""

from __future__ import annotations

import csv
import json
import random
from datetime import date, timedelta
from pathlib import Path

DATA = Path(__file__).resolve().parents[1] / "data"
rng = random.Random(42)

COMPANIES = ["Nimbus Analytics", "Orchid Labs", "Lumen Logistics", "Kite Health", "Vector Retail",
             "Helix AI", "Tanjong Games", "Pulse Media", "Quartz Cloud", "Saffron Foods",
             "Beacon EdTech", "Cobalt Mobility", "Delta Travel", "Ember Energy", "Fjord Security",
             "Granite Robotics", "Juniper Data", "Monsoon Labs"]  # fmt: skip
ROLES = {
    "AI/ML Engineer": ["Machine Learning Engineer", "AI Engineer", "Applied Scientist",
                       "MLOps Engineer"],
    "Data Analyst": ["Data Analyst", "Product Analyst", "Business Intelligence Analyst"],
    "Data Engineer": ["Data Engineer", "Analytics Engineer", "Data Platform Engineer"],
    "Software Engineer": ["Software Engineer", "Backend Engineer", "Platform Engineer"],
}  # fmt: skip
SOURCES = (
    ["linkedin"] * 4
    + ["careers_page"] * 3
    + ["referral"] * 2
    + ["job_board", "recruiter"]
    + ["discovered"] * 3
)
REPLY_P = {"referral": 0.7, "recruiter": 0.55, "discovered": 0.4, "careers_page": 0.3,
           "linkedin": 0.2, "job_board": 0.15}  # fmt: skip

SKILLS = {
    "AI/ML Engineer": {"Python": 0.9, "PyTorch": 0.6, "LLMs": 0.55, "MLOps": 0.5,
                       "Kubernetes": 0.4, "Docker": 0.45, "AWS": 0.4, "SQL": 0.35,
                       "RAG": 0.3, "Vector Databases": 0.25, "Spark": 0.15,
                       "Statistics": 0.3, "Fine-tuning": 0.25},
    "Data Analyst": {"SQL": 0.95, "Python": 0.6, "Tableau": 0.5, "Statistics": 0.55,
                     "A/B Testing": 0.45, "Power BI": 0.3, "Excel": 0.5, "dbt": 0.2,
                     "Stakeholder Management": 0.6, "Data Visualization": 0.5},
    "Data Engineer": {"Python": 0.85, "SQL": 0.9, "Apache Spark": 0.6, "Airflow": 0.55,
                      "dbt": 0.4, "Apache Kafka": 0.4, "Data Modeling": 0.45, "AWS": 0.45,
                      "Snowflake": 0.3, "Docker": 0.35, "Kubernetes": 0.25, "ETL": 0.6},
    "Software Engineer": {"Python": 0.5, "Go": 0.4, "Java": 0.35, "TypeScript": 0.4,
                          "Kubernetes": 0.55, "Docker": 0.55, "PostgreSQL": 0.45,
                          "REST APIs": 0.5, "Linux": 0.45, "CI/CD": 0.4, "AWS": 0.45,
                          "Distributed Systems": 0.35, "Observability": 0.3},
}  # fmt: skip
CV_SKILLS = ["Python", "SQL", "PyTorch", "scikit-learn", "Pandas", "AWS", "Git", "CI/CD",
             "Machine Learning", "Deep Learning", "Data Visualization", "Statistics",
             "Stakeholder Management", "Excel"]  # fmt: skip
LOCATIONS = ["Singapore"] * 5 + ["Remote - APAC", "Bangkok"]


def make_applications() -> list[dict]:
    rows, start = [], date(2026, 9, 1)
    for _ in range(40):
        role_group = rng.choice(list(ROLES))
        src = rng.choice(SOURCES)
        d = start + timedelta(days=rng.randint(0, 85))
        ev, cur = [], d
        if rng.random() < REPLY_P[src]:
            cur += timedelta(days=rng.randint(3, 18))
            ev.append(("recruiter_screen", cur))
            if rng.random() < 0.6:
                if rng.random() < 0.5:
                    cur += timedelta(days=rng.randint(2, 7))
                    ev.append(("assessment", cur))
                cur += timedelta(days=rng.randint(4, 12))
                ev.append(("interview", cur))
                if rng.random() < 0.25:
                    cur += timedelta(days=rng.randint(5, 14))
                    ev.append(("offer", cur))
                elif rng.random() < 0.6:
                    cur += timedelta(days=rng.randint(3, 10))
                    ev.append(("rejected", cur))
            elif rng.random() < 0.5:
                cur += timedelta(days=rng.randint(3, 10))
                ev.append(("rejected", cur))
        elif rng.random() < 0.35:
            cur += timedelta(days=rng.randint(10, 30))
            ev.append(("rejected", cur))
        ev = [e for e in ev if e[1] <= date(2026, 12, 2)]
        rows.append({
            "company": rng.choice(COMPANIES),
            "role": rng.choice(ROLES[role_group]),
            "location": rng.choice(LOCATIONS),
            "job_url": "",
            "source": src,
            "resume_version": rng.choice(["v1", "v2", "v2", "v3"]),
            "applied_date": d.isoformat(),
            "salary_range": "",
            "events": ";".join(f"{t}@{x.isoformat()}" for t, x in ev),
            "notes": "",
        })  # fmt: skip
    rows.sort(key=lambda r: r["applied_date"])
    return rows


def make_postings() -> list[dict]:
    postings, pid = [], 1
    for _ in range(140):
        role_group = rng.choice(list(ROLES))
        title = rng.choice(ROLES[role_group])
        src = rng.choice(["greenhouse", "lever", "ashby", "linkedin_email"])
        passed = rng.random() < 0.45
        has_desc = src != "linkedin_email" or rng.random() < 0.6
        score = round(rng.uniform(35, 92), 1) if passed else None
        if not passed:
            status = "filtered"
        else:
            status = rng.choices(["new", "notified", "applied", "dismissed"], [3, 5, 1, 1])[0]
        skills = []
        if passed:
            for sk, p in SKILLS[role_group].items():
                if rng.random() < (p if has_desc else p * 0.3):
                    imp = "required" if rng.random() < 0.65 else "nice_to_have"
                    skills.append({"skill": sk, "importance": imp,
                                   "method": "llm" if has_desc else "title"})  # fmt: skip
        postings.append({
            "id": pid,
            "source": src,
            "company": rng.choice(COMPANIES),
            "title": title,
            "location": rng.choice(LOCATIONS),
            "url": None,
            "status": status,
            "score": score,
            "score_reason": "Synthetic demo posting" if passed else None,
            "matched_role": role_group if passed else None,
            "filter_reason": None if passed else rng.choice(
                ["role_mismatch"] * 5 + ["location_mismatch"] * 3 + ["seniority:senior"] * 2),
            "first_seen_at": None,
            "notified_at": status in ("notified", "applied", "dismissed") or None,
            "description_status": "fetched" if has_desc else "failed",
            "skills": skills if passed else None,
            "has_description": has_desc,
        })  # fmt: skip
        pid += 1
    return postings


def main() -> None:
    apps = make_applications()
    with (DATA / "demo_seed.csv").open("w", newline="", encoding="utf-8") as fh:
        w = csv.DictWriter(fh, fieldnames=list(apps[0]))
        w.writeheader()
        w.writerows(apps)
    (DATA / "demo_discovery.json").write_text(
        json.dumps({"postings": make_postings(), "cv_skills": CV_SKILLS}, indent=1) + "\n",
        encoding="utf-8",
    )
    print(f"wrote {len(apps)} applications and demo discovery data to {DATA}")


if __name__ == "__main__":
    main()
