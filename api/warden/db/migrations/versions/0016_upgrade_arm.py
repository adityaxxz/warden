"""Upgrade jobs record their eval arm (Checkpoint 4.2, D-46).

Revision ID: 0016_upgrade_arm
Revises: 0015_api_tokens
Create Date: 2026-12-14
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0016_upgrade_arm"
down_revision: str | None = "0015_api_tokens"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "upgrade_jobs",
        sa.Column("arm", sa.String(8), server_default="warden", nullable=False),
    )


def downgrade() -> None:
    op.drop_column("upgrade_jobs", "arm")
