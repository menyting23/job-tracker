from datetime import date

import pytest
from sqlalchemy import select

from jobtracker.models import Application, Event
from jobtracker.services import ingest
from jobtracker.stages import EventType

D = date(2026, 11, 1)


def test_quick_add_creates_applied_event(session):
    app = ingest.quick_add(
        session, company="Acme", role="Data Analyst", source="linkedin", applied_date=D
    )
    events = session.scalars(select(Event).where(Event.application_id == app.id)).all()
    assert [e.event_type for e in events] == ["applied"]
    assert app.current_stage == "applied"


def test_quick_add_saved(session):
    app = ingest.quick_add(
        session, company="Acme", role="DA", applied_date=D, initial_event=EventType.saved
    )
    assert app.current_stage == "saved"


def test_duplicate_same_company_role_date_rejected(session):
    ingest.quick_add(session, company="Acme", role="Data Analyst", applied_date=D)
    with pytest.raises(ingest.DuplicateApplicationError):
        ingest.quick_add(session, company="  acme ", role="data analyst", applied_date=D)


def test_duplicate_by_url(session):
    ingest.quick_add(session, company="Acme", role="DA", applied_date=D, job_url="https://x/1")
    with pytest.raises(ingest.DuplicateApplicationError):
        ingest.quick_add(session, company="Other", role="Other", job_url="https://x/1")


def test_reapplication_to_same_company_allowed(session):
    ingest.quick_add(session, company="Acme", role="Data Analyst", applied_date=D)
    # different role, same company
    ingest.quick_add(session, company="Acme", role="Data Engineer", applied_date=D)
    # same role months later
    ingest.quick_add(session, company="Acme", role="Data Analyst", applied_date=date(2027, 3, 1))
    assert session.query(Application).filter_by(company="Acme").count() == 3


def test_force_duplicate(session):
    ingest.quick_add(session, company="Acme", role="DA", applied_date=D)
    ingest.quick_add(session, company="Acme", role="DA", applied_date=D, allow_duplicate=True)


def test_add_event_out_of_order_keeps_latest_stage(session):
    app = ingest.quick_add(session, company="Acme", role="DA", applied_date=D)
    ingest.add_event(session, app.id, "interview", date(2026, 11, 20))
    ingest.add_event(session, app.id, "recruiter_screen", date(2026, 11, 10))
    assert app.current_stage == "interview"


def test_add_event_unknown_application(session):
    with pytest.raises(ingest.NotFoundError):
        ingest.add_event(session, 999999, "interview")


def test_application_with_no_events(session):
    app = Application(company="Bare", role="X", source="other")
    session.add(app)
    session.flush()
    ingest.refresh_stage(session, app)
    assert app.current_stage is None


CSV = """company,role,source,applied_date,events
Acme,Data Analyst,linkedin,2026-10-01,recruiter_screen@2026-10-05;interview@2026-10-12
Acme,Data Analyst,linkedin,2026-10-01,
Beta,ML Engineer,referral,2026-10-02,rejected@2026-10-20
Gamma,SWE,not_a_source,2026-10-03,
,Missing company,linkedin,2026-10-03,
Delta,DE,careers_page,2026-10-04,bogus@2026-10-05
"""


def test_import_csv(session):
    r = ingest.import_csv(session, CSV)
    assert r.created == 2
    assert r.skipped_duplicates == 1
    assert len(r.errors) == 3  # bad source, missing company, bad event type
    acme = session.scalars(select(Application).where(Application.company == "Acme")).one()
    assert acme.current_stage == "interview"
    beta = session.scalars(select(Application).where(Application.company == "Beta")).one()
    assert beta.current_stage == "rejected"


def test_import_csv_rerun_is_idempotent(session):
    ingest.import_csv(session, CSV)
    r = ingest.import_csv(session, CSV)
    assert r.created == 0
    assert r.skipped_duplicates == 3


def test_demo_seed_imports_cleanly(session):
    from jobtracker.cli import DEMO_SEED

    with DEMO_SEED.open() as fh:
        r = ingest.import_csv(session, fh)
    assert r.errors == []
    assert r.created == 40
