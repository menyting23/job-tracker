from __future__ import annotations

import os
from collections.abc import Iterator

import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy import create_engine, text
from sqlalchemy.orm import Session

from jobtracker.config import ROOT, normalise_db_url
from jobtracker.profile import Preferences, Profile

TEST_DB_URL = normalise_db_url(
    os.environ.get(
        "TEST_DATABASE_URL",
        "postgresql+psycopg://jobtracker:jobtracker@localhost:5433/jobtracker_test",
    )
)


@pytest.fixture(scope="session")
def engine():
    """Migrate the test DB from scratch (exercises the Alembic migrations too)."""
    cfg = Config(str(ROOT / "alembic.ini"))
    cfg.set_main_option("script_location", str(ROOT / "migrations"))
    cfg.cmd_opts = type("o", (), {"x": [f"url={TEST_DB_URL}"]})()
    command.downgrade(cfg, "base")
    command.upgrade(cfg, "head")
    eng = create_engine(TEST_DB_URL, future=True)
    with eng.begin() as conn:
        conn.execute(
            text("TRUNCATE applications, events, contacts, reminders, job_postings CASCADE")
        )
    yield eng
    eng.dispose()


@pytest.fixture
def session(engine) -> Iterator[Session]:
    """Each test runs in a transaction that is rolled back afterwards."""
    conn = engine.connect()
    trans = conn.begin()
    s = Session(bind=conn, join_transaction_mode="create_savepoint", expire_on_commit=False)
    try:
        yield s
    finally:
        s.close()
        trans.rollback()
        conn.close()


@pytest.fixture
def client(session):
    from fastapi.testclient import TestClient

    from jobtracker.api.main import app
    from jobtracker.db import get_db

    app.dependency_overrides[get_db] = lambda: session
    with TestClient(app) as c:
        yield c
    app.dependency_overrides.clear()


PREFS = {
    "roles": [
        {
            "name": "AI/ML Engineer",
            "weight": 1.0,
            "keywords": ["machine learning", "ml engineer", "data scientist", "ai"],
        },
        {"name": "Data Analyst", "weight": 0.85, "keywords": ["data analyst", "analytics"]},
        {"name": "Data Engineer", "weight": 0.7, "keywords": ["data engineer"]},
        {"name": "Software Engineer", "weight": 0.7, "keywords": ["software engineer"]},
    ],
    "locations": [
        {"name": "Singapore", "weight": 1.0, "patterns": ["singapore"]},
        {
            "name": "Remote (APAC)",
            "weight": 0.9,
            "patterns": ["remote"],
            "requires": ["apac", "asia", "anywhere"],
        },
        {"name": "Bangkok", "weight": 0.75, "patterns": ["bangkok"]},
    ],
    "job_types": ["full_time", "internship", "part_time", "contract"],
    "exclude_title_keywords": ["senior", "lead", "principal", "staff", "director"],
    "seniority": "early to mid career",
    "exclude_title_any": ["product manager", "sales"],
    "remote_exclude_regions": ["united states", "europe"],
    "min_score": 40,
}


@pytest.fixture
def prefs() -> Preferences:
    return Preferences.from_dict(PREFS)


@pytest.fixture
def profile(prefs) -> Profile:
    return Profile(cv_text="Machine learning engineer. Python, SQL, PyTorch.", prefs=prefs)
