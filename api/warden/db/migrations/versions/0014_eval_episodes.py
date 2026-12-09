"""Eval episodes (Checkpoint 4.1, D-44): one row per episode, its spec and its raw log.

Revision ID: 0014_eval_episodes
Revises: 0013_capacity
Create Date: 2026-12-09
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0014_eval_episodes"
down_revision: str | None = "0013_capacity"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "eval_episodes",
        sa.Column("id", sa.String(200), primary_key=True),
        sa.Column("batch", sa.String(64), nullable=False),
        sa.Column("scenario", sa.String(64), nullable=False),
        sa.Column("split", sa.String(8), nullable=False),
        sa.Column("condition", sa.String(16), nullable=False),
        sa.Column("repeat", sa.Integer(), nullable=False),
        sa.Column("provider", sa.String(16), nullable=False),
        sa.Column("status", sa.String(16), nullable=False),
        sa.Column("spec", postgresql.JSONB(), nullable=False),
        sa.Column("result", postgresql.JSONB(), nullable=True),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.Column("finished_at", sa.DateTime(timezone=True), nullable=True),
    )
    op.create_index("ix_eval_episodes_batch", "eval_episodes", ["batch"])


def downgrade() -> None:
    op.drop_index("ix_eval_episodes_batch", table_name="eval_episodes")
    op.drop_table("eval_episodes")
