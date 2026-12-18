from __future__ import annotations

from datetime import date, datetime

from pgvector.sqlalchemy import Vector
from sqlalchemy import (
    CheckConstraint,
    Date,
    DateTime,
    Float,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
    func,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship

from jobtracker.stages import EventType, Source

EMBED_DIM = 384


def _in(col: str, values) -> str:
    return f"{col} IN ({', '.join(repr(v.value) for v in values)})"


class Base(DeclarativeBase):
    pass


class Contact(Base):
    __tablename__ = "contacts"

    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String(200))
    company: Mapped[str | None] = mapped_column(String(200))
    role: Mapped[str | None] = mapped_column(String(200))
    channel: Mapped[str | None] = mapped_column(String(100))


class Application(Base):
    __tablename__ = "applications"
    __table_args__ = (
        CheckConstraint(_in("source", Source), name="ck_applications_source"),
        Index("ix_applications_company_role", "company", "role"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    company: Mapped[str] = mapped_column(String(200))
    role: Mapped[str] = mapped_column(String(300))
    location: Mapped[str | None] = mapped_column(String(200))
    job_url: Mapped[str | None] = mapped_column(Text)
    source: Mapped[str] = mapped_column(String(50), default=Source.other.value)
    resume_version: Mapped[str | None] = mapped_column(String(50))
    applied_date: Mapped[date | None] = mapped_column(Date)
    referrer_id: Mapped[int | None] = mapped_column(ForeignKey("contacts.id", ondelete="SET NULL"))
    salary_range: Mapped[str | None] = mapped_column(String(100))
    current_stage: Mapped[str | None] = mapped_column(String(50))
    posting_id: Mapped[int | None] = mapped_column(
        ForeignKey(
            "job_postings.id",
            ondelete="SET NULL",
            use_alter=True,
            name="fk_applications_posting_id",
        )
    )
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())

    events: Mapped[list[Event]] = relationship(
        back_populates="application",
        cascade="all, delete-orphan",
        order_by="(Event.event_date, Event.id)",
    )
    referrer: Mapped[Contact | None] = relationship()


class Event(Base):
    __tablename__ = "events"
    __table_args__ = (
        CheckConstraint(_in("event_type", EventType), name="ck_events_event_type"),
        Index("ix_events_application_date", "application_id", "event_date"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    application_id: Mapped[int] = mapped_column(ForeignKey("applications.id", ondelete="CASCADE"))
    event_type: Mapped[str] = mapped_column(String(50))
    event_date: Mapped[date] = mapped_column(Date)
    notes: Mapped[str | None] = mapped_column(Text)

    application: Mapped[Application] = relationship(back_populates="events")


class Reminder(Base):
    __tablename__ = "reminders"
    __table_args__ = (
        CheckConstraint("status IN ('pending', 'sent', 'done')", name="ck_reminders_status"),
        UniqueConstraint(
            "application_id", "rule_triggered", "trigger_key", name="uq_reminders_app_rule_key"
        ),
        Index("ix_reminders_status", "status"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    application_id: Mapped[int] = mapped_column(ForeignKey("applications.id", ondelete="CASCADE"))
    rule_triggered: Mapped[str] = mapped_column(String(100))
    due_date: Mapped[date] = mapped_column(Date)
    status: Mapped[str] = mapped_column(String(20), default="pending", server_default="pending")
    # Phase 4 (migration 0005)
    trigger_key: Mapped[str] = mapped_column(String(50), default="", server_default="")
    detail: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    last_sent_on: Mapped[date | None] = mapped_column(Date)
    snoozed_until: Mapped[date | None] = mapped_column(Date)
    resolution: Mapped[str | None] = mapped_column(String(20))
    resolved_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    application: Mapped[Application] = relationship()


class JobPosting(Base):
    """A discovered opening (Phase 2)."""

    __tablename__ = "job_postings"
    __table_args__ = (
        UniqueConstraint("source", "external_id", name="uq_job_postings_source_external"),
        CheckConstraint(
            "status IN ('new', 'filtered', 'notified', 'applied', 'dismissed')",
            name="ck_job_postings_status",
        ),
        Index("ix_job_postings_status", "status"),
        Index("ix_job_postings_url", "url"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    source: Mapped[str] = mapped_column(String(50))  # greenhouse, linkedin_email
    external_id: Mapped[str] = mapped_column(String(200))
    company: Mapped[str] = mapped_column(String(200))
    title: Mapped[str] = mapped_column(String(300))
    location: Mapped[str | None] = mapped_column(String(300))
    url: Mapped[str | None] = mapped_column(Text)
    description: Mapped[str | None] = mapped_column(Text)
    posted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    first_seen_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )
    embedding = mapped_column(Vector(EMBED_DIM), nullable=True)
    score: Mapped[float | None] = mapped_column(Float)
    score_reason: Mapped[str | None] = mapped_column(Text)
    filter_reason: Mapped[str | None] = mapped_column(String(200))
    matched_role: Mapped[str | None] = mapped_column(String(100))
    status: Mapped[str] = mapped_column(String(20), default="new", server_default="new")
    notified_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    # Phase 3: LinkedIn description fetch + skills
    description_status: Mapped[str] = mapped_column(
        String(20), default="none", server_default="none"
    )
    description_attempts: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    description_fetched_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    skills: Mapped[list | None] = mapped_column(JSONB)
    skills_extracted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class CVSkills(Base):
    """Cache of skills extracted from the CV, keyed by CV text hash."""

    __tablename__ = "cv_skills"

    cv_hash: Mapped[str] = mapped_column(String(64), primary_key=True)
    skills: Mapped[list] = mapped_column(JSONB)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class SkillSnapshot(Base):
    """Weekly skills-gap report, used to compute week-over-week change."""

    __tablename__ = "skill_snapshots"

    id: Mapped[int] = mapped_column(primary_key=True)
    taken_on: Mapped[date] = mapped_column(Date, unique=True)
    postings: Mapped[int] = mapped_column(Integer)
    report: Mapped[dict] = mapped_column(JSONB)


class SkillEvidence(Base):
    """What you told the bot about a skill gap (migration 0006)."""

    __tablename__ = "skill_evidence"
    __table_args__ = (
        CheckConstraint(
            "status IN ('asked', 'have', 'partial', 'none')", name="ck_skill_evidence_status"
        ),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    skill_key: Mapped[str] = mapped_column(String(100), unique=True)
    skill: Mapped[str] = mapped_column(String(100))
    status: Mapped[str] = mapped_column(String(20), default="asked", server_default="asked")
    detail: Mapped[str | None] = mapped_column(Text)
    bullet: Mapped[str | None] = mapped_column(Text)
    source: Mapped[str] = mapped_column(String(20), default="chat", server_default="chat")
    asked_on: Mapped[date | None] = mapped_column(Date)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
