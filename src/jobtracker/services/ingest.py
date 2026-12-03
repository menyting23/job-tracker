"""Application logging: quick-add, events, CSV import."""

from __future__ import annotations

import csv
import io
from dataclasses import dataclass, field
from datetime import date
from typing import IO

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from jobtracker.models import Application, Event
from jobtracker.stages import EventType, Source, derive_current_stage


class DuplicateApplicationError(ValueError):
    def __init__(self, existing: Application):
        self.existing = existing
        super().__init__(
            f"Duplicate of application #{existing.id} "
            f"({existing.company} / {existing.role}, {existing.applied_date})"
        )


class NotFoundError(LookupError):
    pass


def find_duplicate(
    session: Session,
    company: str,
    role: str,
    applied_date: date | None,
    job_url: str | None = None,
) -> Application | None:
    """Same job URL, or same company + role + applied date (case-insensitive).

    Re-applying to the same company for a different role, or the same role on a
    different date, is a legitimate re-application and is NOT a duplicate.
    """
    if job_url:
        hit = session.scalar(select(Application).where(Application.job_url == job_url))
        if hit:
            return hit
    stmt = select(Application).where(
        func.lower(Application.company) == company.strip().lower(),
        func.lower(Application.role) == role.strip().lower(),
        Application.applied_date == applied_date,
    )
    return session.scalars(stmt).first()


def refresh_stage(session: Session, app: Application) -> None:
    session.flush()
    rows = session.execute(
        select(Event.event_type, Event.event_date, Event.id).where(Event.application_id == app.id)
    ).all()
    app.current_stage = derive_current_stage(rows)


def quick_add(
    session: Session,
    *,
    company: str,
    role: str,
    source: str | Source = Source.other,
    resume_version: str | None = None,
    applied_date: date | None = None,
    location: str | None = None,
    job_url: str | None = None,
    salary_range: str | None = None,
    referrer_id: int | None = None,
    posting_id: int | None = None,
    notes: str | None = None,
    initial_event: EventType = EventType.applied,
    allow_duplicate: bool = False,
) -> Application:
    applied_date = applied_date or date.today()
    company, role = company.strip(), role.strip()
    if not allow_duplicate:
        dup = find_duplicate(session, company, role, applied_date, job_url)
        if dup:
            raise DuplicateApplicationError(dup)
    app = Application(
        company=company,
        role=role,
        source=Source(source).value,
        resume_version=resume_version,
        applied_date=applied_date,
        location=location,
        job_url=job_url,
        salary_range=salary_range,
        referrer_id=referrer_id,
        posting_id=posting_id,
    )
    session.add(app)
    session.flush()
    session.add(
        Event(
            application_id=app.id,
            event_type=initial_event.value,
            event_date=applied_date,
            notes=notes,
        )
    )
    refresh_stage(session, app)
    return app


def add_event(
    session: Session,
    application_id: int,
    event_type: str | EventType,
    event_date: date | None = None,
    notes: str | None = None,
) -> Event:
    app = session.get(Application, application_id)
    if app is None:
        raise NotFoundError(f"Application #{application_id} not found")
    ev = Event(
        application_id=app.id,
        event_type=EventType(event_type).value,
        event_date=event_date or date.today(),
        notes=notes,
    )
    session.add(ev)
    refresh_stage(session, app)
    return ev


# ---------------------------------------------------------------- CSV import

CSV_COLUMNS = [
    "company",
    "role",
    "location",
    "job_url",
    "source",
    "resume_version",
    "applied_date",
    "salary_range",
    "events",
    "notes",
]


@dataclass
class ImportResult:
    created: int = 0
    skipped_duplicates: int = 0
    errors: list[str] = field(default_factory=list)


def _parse_events(raw: str) -> list[tuple[EventType, date]]:
    """Parse 'recruiter_screen@2026-10-01;interview@2026-10-10'."""
    out = []
    for chunk in filter(None, (c.strip() for c in (raw or "").split(";"))):
        etype, _, d = chunk.partition("@")
        out.append((EventType(etype.strip()), date.fromisoformat(d.strip())))
    return out


def import_csv(session: Session, fh: IO[str] | str) -> ImportResult:
    """Import applications from CSV. Duplicates (incl. within the file) are skipped.

    Required columns: company, role. Optional: see CSV_COLUMNS. The `events`
    column holds extra events as `type@YYYY-MM-DD` separated by `;`.
    """
    if isinstance(fh, str):
        fh = io.StringIO(fh)
    reader = csv.DictReader(fh)
    result = ImportResult()
    for lineno, row in enumerate(reader, start=2):
        row = {k.strip(): (v or "").strip() for k, v in row.items() if k}
        try:
            if not row.get("company") or not row.get("role"):
                raise ValueError("company and role are required")
            applied = date.fromisoformat(row["applied_date"]) if row.get("applied_date") else None
            extra = _parse_events(row.get("events", ""))
            with session.begin_nested():
                app = quick_add(
                    session,
                    company=row["company"],
                    role=row["role"],
                    source=row.get("source") or Source.other,
                    resume_version=row.get("resume_version") or None,
                    applied_date=applied,
                    location=row.get("location") or None,
                    job_url=row.get("job_url") or None,
                    salary_range=row.get("salary_range") or None,
                    notes=row.get("notes") or None,
                )
                for etype, d in extra:
                    session.add(Event(application_id=app.id, event_type=etype.value, event_date=d))
                refresh_stage(session, app)
            result.created += 1
        except DuplicateApplicationError:
            result.skipped_duplicates += 1
        except (ValueError, KeyError) as exc:
            result.errors.append(f"line {lineno}: {exc}")
    session.flush()
    return result
