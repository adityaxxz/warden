"""Upgrade jobs (what a job works on) and pushed commits (CI wait routing) for Checkpoint 3.3.

Revision ID: 0007_upgrade_jobs
Revises: 0006_sandbox
Create Date: 2026-12-03
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0007_upgrade_jobs"
down_revision: str | None = "0006_sandbox"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "upgrade_jobs",
        sa.Column("job_id", sa.String(64), primary_key=True),
        sa.Column("repo", sa.String(255), nullable=False),
        sa.Column("installation_id", sa.BigInteger(), nullable=False),
        sa.Column("pr_number", sa.Integer(), nullable=False),
        sa.Column("head_sha", sa.String(40), nullable=False),
        sa.Column("head_ref", sa.String(255), nullable=False),
        sa.Column("base_branch", sa.String(255), nullable=False),
        sa.Column("title", sa.Text(), nullable=False),
        sa.Column("bump", sa.String(8), nullable=False),
        sa.Column("packages", sa.Text(), nullable=False),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
    )
    op.create_table(
        "pushed_commits",
        sa.Column("sha", sa.String(40), primary_key=True),
        sa.Column("job_id", sa.String(64), nullable=False),
        sa.Column("repo", sa.String(255), nullable=False),
        sa.Column("branch", sa.String(255), nullable=False),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
    )
    op.create_index("ix_pushed_commits_job_id", "pushed_commits", ["job_id"])


def downgrade() -> None:
    op.drop_index("ix_pushed_commits_job_id", table_name="pushed_commits")
    op.drop_table("pushed_commits")
    op.drop_table("upgrade_jobs")
