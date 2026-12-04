"""Phase 3: LinkedIn description fetch state, posting skills, CV skills cache, weekly snapshots.

Revision ID: 0003
Revises: 0002
"""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB

revision = "0003"
down_revision = "0002"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "job_postings",
        sa.Column("description_status", sa.String(20), nullable=False, server_default="none"),
    )
    op.add_column(
        "job_postings",
        sa.Column("description_attempts", sa.Integer, nullable=False, server_default="0"),
    )
    op.add_column("job_postings", sa.Column("description_fetched_at", sa.DateTime(timezone=True)))
    op.add_column("job_postings", sa.Column("skills", JSONB))
    op.add_column("job_postings", sa.Column("skills_extracted_at", sa.DateTime(timezone=True)))
    op.create_check_constraint(
        "ck_job_postings_description_status",
        "job_postings",
        "description_status IN ('none', 'pending', 'fetched', 'failed')",
    )
    op.create_index("ix_job_postings_description_status", "job_postings", ["description_status"])
    # Existing postings with a real description count as fetched.
    op.execute(
        "UPDATE job_postings SET description_status = 'fetched' "
        "WHERE coalesce(length(description), 0) > 200"
    )

    op.create_table(
        "cv_skills",
        sa.Column("cv_hash", sa.String(64), primary_key=True),
        sa.Column("skills", JSONB, nullable=False),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
    )
    op.create_table(
        "skill_snapshots",
        sa.Column("id", sa.Integer, primary_key=True),
        sa.Column("taken_on", sa.Date, nullable=False, unique=True),
        sa.Column("postings", sa.Integer, nullable=False),
        sa.Column("report", JSONB, nullable=False),
    )


def downgrade() -> None:
    op.drop_table("skill_snapshots")
    op.drop_table("cv_skills")
    op.drop_index("ix_job_postings_description_status", table_name="job_postings")
    op.drop_constraint("ck_job_postings_description_status", "job_postings", type_="check")
    for col in (
        "skills_extracted_at",
        "skills",
        "description_fetched_at",
        "description_attempts",
        "description_status",
    ):
        op.drop_column("job_postings", col)
