"""Capacity and sign-ups (D-32, Checkpoint 3.8): when an upgrade job was admitted, which pool and
account it is charged to, why and until when it waits, who switched each repo on, and runtime
flags (the kill switch).

Revision ID: 0013_capacity
Revises: 0012_tenancy
Create Date: 2026-12-09
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0013_capacity"
down_revision: str | None = "0012_tenancy"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def _account_fk(name: str) -> sa.Column[int]:
    return sa.Column(
        name, sa.BigInteger(), sa.ForeignKey("accounts.id", ondelete="SET NULL"), nullable=True
    )


def upgrade() -> None:
    op.add_column(
        "upgrade_jobs", sa.Column("admitted_at", sa.DateTime(timezone=True), nullable=True)
    )
    op.add_column(
        "upgrade_jobs", sa.Column("queued_until", sa.DateTime(timezone=True), nullable=True)
    )
    op.add_column("upgrade_jobs", sa.Column("queue_reason", sa.Text(), nullable=True))
    op.add_column("upgrade_jobs", sa.Column("pool", sa.String(16), nullable=True))
    # Caps count per person: a job is charged to the account that switched its repo on (in an
    # organization, each member has their own allowance).
    op.add_column("upgrade_jobs", _account_fk("account_id"))
    op.create_index(
        "ix_upgrade_jobs_account_admitted", "upgrade_jobs", ["account_id", "admitted_at"]
    )
    op.add_column("repos", _account_fk("enabled_by"))
    # The dashboard switches repos on as the tenant role (0012 grants UPDATE per column).
    op.execute("GRANT UPDATE (enabled_by) ON repos TO warden_tenant")
    # Repos switched on before 3.8: the installation's admin if one is linked, else its first
    # allowed account.
    op.execute(
        """
        UPDATE repos SET enabled_by = (
            SELECT a.id FROM account_installations ai JOIN accounts a ON a.id = ai.account_id
            WHERE ai.installation_id = repos.installation_id
              AND (a.role = 'admin' OR a.beta_status = 'allowed')
            ORDER BY (a.role = 'admin') DESC, a.id LIMIT 1
        ) WHERE enabled
        """
    )
    # Jobs that ran before 3.8 count as admitted when they were created.
    op.execute("UPDATE upgrade_jobs SET admitted_at = created_at")
    op.create_table(
        "runtime_flags",
        sa.Column("name", sa.String(64), primary_key=True),
        sa.Column("value", sa.Text(), nullable=False),
        sa.Column("updated_by", sa.String(100), nullable=True),
        sa.Column(
            "updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
    )


def downgrade() -> None:
    op.drop_table("runtime_flags")
    op.drop_column("repos", "enabled_by")
    op.drop_index("ix_upgrade_jobs_account_admitted", table_name="upgrade_jobs")
    op.drop_column("upgrade_jobs", "account_id")
    op.drop_column("upgrade_jobs", "pool")
    op.drop_column("upgrade_jobs", "queue_reason")
    op.drop_column("upgrade_jobs", "queued_until")
    op.drop_column("upgrade_jobs", "admitted_at")
