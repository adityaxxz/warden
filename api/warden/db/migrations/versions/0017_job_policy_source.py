"""Jobs record where their policy came from: a committed file, a preset, or none.

The job page names the policy a job ran under. Matching the stored fingerprint against today's
preset text would relabel older jobs as a custom file once a preset's rules change, so the source
is saved when the job starts. Older jobs keep NULL and fall back to the fingerprint match.

Revision ID: 0017_job_policy_source
Revises: 0016_upgrade_arm
Create Date: 2026-12-15
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0017_job_policy_source"
down_revision: str | None = "0016_upgrade_arm"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    # The tenant role's table-wide SELECT on jobs (0012) covers the new column.
    op.add_column("jobs", sa.Column("policy_source", sa.String(16), nullable=True))


def downgrade() -> None:
    op.drop_column("jobs", "policy_source")
