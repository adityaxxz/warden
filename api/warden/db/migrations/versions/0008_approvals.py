"""Approvals (D-25, Checkpoint 3.4) and the Renovate PR's release notes on upgrade jobs.

Revision ID: 0008_approvals
Revises: 0007_upgrade_jobs
Create Date: 2026-12-03
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0008_approvals"
down_revision: str | None = "0007_upgrade_jobs"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "approvals",
        sa.Column("call_key", sa.String(128), primary_key=True),
        sa.Column("job_id", sa.String(64), nullable=False),
        sa.Column("tool", sa.String(64), nullable=False),
        sa.Column("rule_id", sa.String(100), nullable=False),
        sa.Column("reason", sa.Text(), nullable=False, server_default=""),
        sa.Column("request", sa.Text(), nullable=False),
        sa.Column("status", sa.String(16), nullable=False),
        sa.Column("decided_by", sa.String(100), nullable=True),
        sa.Column("note", sa.Text(), nullable=True),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.Column("decided_at", sa.DateTime(timezone=True), nullable=True),
    )
    op.create_index("ix_approvals_job_id", "approvals", ["job_id"])
    op.create_index("ix_approvals_status", "approvals", ["status"])
    op.add_column(
        "upgrade_jobs",
        sa.Column("release_notes", sa.Text(), nullable=False, server_default=""),
    )


def downgrade() -> None:
    op.drop_column("upgrade_jobs", "release_notes")
    op.drop_index("ix_approvals_status", table_name="approvals")
    op.drop_index("ix_approvals_job_id", table_name="approvals")
    op.drop_table("approvals")
