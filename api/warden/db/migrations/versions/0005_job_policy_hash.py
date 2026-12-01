"""Add jobs.policy_hash: which policy file version was enforced for each job.

Revision ID: 0005_job_policy_hash
Revises: 0004_audit_call_key
Create Date: 2026-12-02
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0005_job_policy_hash"
down_revision: str | None = "0004_audit_call_key"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("jobs", sa.Column("policy_hash", sa.String(64), nullable=True))


def downgrade() -> None:
    op.drop_column("jobs", "policy_hash")
