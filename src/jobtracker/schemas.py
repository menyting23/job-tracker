from __future__ import annotations

from datetime import date, datetime

from pydantic import BaseModel, ConfigDict, Field, HttpUrl

from jobtracker.stages import EventType, Source


class ORM(BaseModel):
    model_config = ConfigDict(from_attributes=True)


class ContactIn(BaseModel):
    name: str = Field(min_length=1)
    company: str | None = None
    role: str | None = None
    channel: str | None = None


class ContactOut(ORM, ContactIn):
    id: int


class EventIn(BaseModel):
    event_type: EventType
    event_date: date | None = None  # defaults to today
    notes: str | None = None


class EventOut(ORM):
    id: int
    application_id: int
    event_type: str
    event_date: date
    notes: str | None


class ApplicationIn(BaseModel):
    company: str = Field(min_length=1)
    role: str = Field(min_length=1)
    location: str | None = None
    job_url: HttpUrl | None = None
    source: Source = Source.other
    resume_version: str | None = None
    applied_date: date | None = None  # defaults to today
    referrer_id: int | None = None
    salary_range: str | None = None
    notes: str | None = None
    allow_duplicate: bool = False


class ApplicationOut(ORM):
    id: int
    company: str
    role: str
    location: str | None
    job_url: str | None
    source: str
    resume_version: str | None
    applied_date: date | None
    referrer_id: int | None
    salary_range: str | None
    current_stage: str | None
    posting_id: int | None
    created_at: datetime


class ApplicationDetail(ApplicationOut):
    events: list[EventOut]


class ImportResultOut(BaseModel):
    created: int
    skipped_duplicates: int
    errors: list[str]


class PostingOut(ORM):
    id: int
    source: str
    company: str
    title: str
    location: str | None
    url: str | None
    score: float | None
    score_reason: str | None
    matched_role: str | None
    status: str
    first_seen_at: datetime
