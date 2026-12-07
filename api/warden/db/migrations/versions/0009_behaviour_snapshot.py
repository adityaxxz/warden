"""Behaviour snapshot (D-40): the job's probe and what it recorded on the old version.

Revision ID: 0009_behaviour_snapshot
Revises: 0008_approvals
Create Date: 2026-12-07
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0009_behaviour_snapshot"
down_revision: str | None = "0008_approvals"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("upgrade_jobs", sa.Column("behaviour_probe", sa.Text(), nullable=True))
    op.add_column("upgrade_jobs", sa.Column("behaviour_baseline", sa.Text(), nullable=True))


def downgrade() -> None:
    op.drop_column("upgrade_jobs", "behaviour_baseline")
    op.drop_column("upgrade_jobs", "behaviour_probe")
