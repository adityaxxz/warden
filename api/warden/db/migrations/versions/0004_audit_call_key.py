"""Add audit_log.call_key so a re-run tool step never writes a second audit row.

Revision ID: 0004_audit_call_key
Revises: 0003_llm_budget
Create Date: 2026-12-02
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0004_audit_call_key"
down_revision: str | None = "0003_llm_budget"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("audit_log", sa.Column("call_key", sa.String(160), nullable=True))
    # Unique, but NULLs never conflict: rows written outside the agent loop need no key.
    op.create_index("ux_audit_log_call_key", "audit_log", ["call_key"], unique=True)


def downgrade() -> None:
    op.drop_index("ux_audit_log_call_key", table_name="audit_log")
    op.drop_column("audit_log", "call_key")
