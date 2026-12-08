"""Last working state (D-42): the job's files as they were when run_tests last passed.

Revision ID: 0011_green_state
Revises: 0010_accounts
Create Date: 2026-12-08
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0011_green_state"
down_revision: str | None = "0010_accounts"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("upgrade_jobs", sa.Column("green_files", sa.Text(), nullable=True))


def downgrade() -> None:
    op.drop_column("upgrade_jobs", "green_files")
