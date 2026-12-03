"""Initial schema: applications, events, contacts, reminders.

Revision ID: 0001
Revises:
"""

import sqlalchemy as sa
from alembic import op

revision = "0001"
down_revision = None
branch_labels = None
depends_on = None

EVENT_TYPES = (
    "saved",
    "applied",
    "recruiter_screen",
    "assessment",
    "interview",
    "offer",
    "rejected",
    "withdrawn",
    "ghosted",
    "followup_sent",
)
SOURCES = (
    "referral",
    "linkedin",
    "careers_page",
    "job_board",
    "recruiter",
    "discovered",
    "other",
)


def _in(col, values):
    return f"{col} IN ({', '.join(repr(v) for v in values)})"


def upgrade() -> None:
    op.create_table(
        "contacts",
        sa.Column("id", sa.Integer, primary_key=True),
        sa.Column("name", sa.String(200), nullable=False),
        sa.Column("company", sa.String(200)),
        sa.Column("role", sa.String(200)),
        sa.Column("channel", sa.String(100)),
    )
    op.create_table(
        "applications",
        sa.Column("id", sa.Integer, primary_key=True),
        sa.Column("company", sa.String(200), nullable=False),
        sa.Column("role", sa.String(300), nullable=False),
        sa.Column("location", sa.String(200)),
        sa.Column("job_url", sa.Text),
        sa.Column("source", sa.String(50), nullable=False, server_default="other"),
        sa.Column("resume_version", sa.String(50)),
        sa.Column("applied_date", sa.Date),
        sa.Column("referrer_id", sa.Integer, sa.ForeignKey("contacts.id", ondelete="SET NULL")),
        sa.Column("salary_range", sa.String(100)),
        sa.Column("current_stage", sa.String(50)),
        # FK to job_postings added in 0002
        sa.Column("posting_id", sa.Integer),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.CheckConstraint(_in("source", SOURCES), name="ck_applications_source"),
    )
    op.create_index("ix_applications_company_role", "applications", ["company", "role"])
    op.create_table(
        "events",
        sa.Column("id", sa.Integer, primary_key=True),
        sa.Column(
            "application_id",
            sa.Integer,
            sa.ForeignKey("applications.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("event_type", sa.String(50), nullable=False),
        sa.Column("event_date", sa.Date, nullable=False),
        sa.Column("notes", sa.Text),
        sa.CheckConstraint(_in("event_type", EVENT_TYPES), name="ck_events_event_type"),
    )
    op.create_index("ix_events_application_date", "events", ["application_id", "event_date"])
    op.create_table(
        "reminders",
        sa.Column("id", sa.Integer, primary_key=True),
        sa.Column(
            "application_id",
            sa.Integer,
            sa.ForeignKey("applications.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("rule_triggered", sa.String(100), nullable=False),
        sa.Column("due_date", sa.Date, nullable=False),
        sa.Column("status", sa.String(20), nullable=False, server_default="pending"),
        sa.CheckConstraint("status IN ('pending', 'sent', 'done')", name="ck_reminders_status"),
    )


def downgrade() -> None:
    op.drop_table("reminders")
    op.drop_index("ix_events_application_date", table_name="events")
    op.drop_table("events")
    op.drop_index("ix_applications_company_role", table_name="applications")
    op.drop_table("applications")
    op.drop_table("contacts")
