"""Discovery: job_postings table with pgvector embeddings.

Revision ID: 0002
Revises: 0001
"""

import sqlalchemy as sa
from alembic import op
from pgvector.sqlalchemy import Vector

revision = "0002"
down_revision = "0001"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("CREATE EXTENSION IF NOT EXISTS vector")
    op.create_table(
        "job_postings",
        sa.Column("id", sa.Integer, primary_key=True),
        sa.Column("source", sa.String(50), nullable=False),
        sa.Column("external_id", sa.String(200), nullable=False),
        sa.Column("company", sa.String(200), nullable=False),
        sa.Column("title", sa.String(300), nullable=False),
        sa.Column("location", sa.String(300)),
        sa.Column("url", sa.Text),
        sa.Column("description", sa.Text),
        sa.Column("posted_at", sa.DateTime(timezone=True)),
        sa.Column(
            "first_seen_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        sa.Column("embedding", Vector(384)),
        sa.Column("score", sa.Float),
        sa.Column("score_reason", sa.Text),
        sa.Column("filter_reason", sa.String(200)),
        sa.Column("matched_role", sa.String(100)),
        sa.Column("status", sa.String(20), nullable=False, server_default="new"),
        sa.Column("notified_at", sa.DateTime(timezone=True)),
        sa.UniqueConstraint("source", "external_id", name="uq_job_postings_source_external"),
        sa.CheckConstraint(
            "status IN ('new', 'filtered', 'notified', 'applied', 'dismissed')",
            name="ck_job_postings_status",
        ),
    )
    op.create_index("ix_job_postings_status", "job_postings", ["status"])
    op.create_index("ix_job_postings_url", "job_postings", ["url"])
    op.create_foreign_key(
        "fk_applications_posting_id",
        "applications",
        "job_postings",
        ["posting_id"],
        ["id"],
        ondelete="SET NULL",
    )


def downgrade() -> None:
    op.drop_constraint("fk_applications_posting_id", "applications", type_="foreignkey")
    op.drop_index("ix_job_postings_url", table_name="job_postings")
    op.drop_index("ix_job_postings_status", table_name="job_postings")
    op.drop_table("job_postings")
