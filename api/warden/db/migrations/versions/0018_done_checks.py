"""Upgrade jobs record what the old version's own checks said (D-66).

Before the agent starts, Warden runs the old version's lint, type check and build; the ones that
pass are required of the upgrade before every push. Saved with the job, so a recovered job checks
against the same list. Older jobs keep NULL and are not checked.

Revision ID: 0018_done_checks
Revises: 0017_job_policy_source
Create Date: 2026-12-31
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0018_done_checks"
down_revision: str | None = "0017_job_policy_source"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("upgrade_jobs", sa.Column("done_checks", sa.Text(), nullable=True))


def downgrade() -> None:
    op.drop_column("upgrade_jobs", "done_checks")
