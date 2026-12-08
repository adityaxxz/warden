"""Tenant isolation (D-31, Checkpoint 3.6): repo link and job stats, approval summary and expiry,
and Postgres row-level security as the second guard behind the tenant data layer.

The tenant key is the installation: an account sees what its installations hold
(account_installations, refreshed from GitHub at every sign-in). Upgrade jobs already carry
`installation_id`; every other job table is reached through `upgrade_jobs`.

Row-level security applies only to the NOLOGIN role `warden_tenant`. Dashboard requests run each
transaction as that role (`SET LOCAL ROLE`) with the account in `warden.account_id`; the app's own
role owns the tables, so workflows, webhooks and migrations are not affected. An unset account
matches nothing (fail closed).

Revision ID: 0012_tenancy
Revises: 0011_green_state
Create Date: 2026-12-09
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0012_tenancy"
down_revision: str | None = "0011_green_state"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

ROLE = "warden_tenant"
VISIBLE = "installation_id IN (SELECT warden_installations())"
VIA_JOB = "job_id IN (SELECT job_id FROM upgrade_jobs)"
# table -> (policy name, command, predicate)
POLICIES: list[tuple[str, str, str, str]] = [
    ("account_installations", "tenant_read", "SELECT", "account_id = warden_account()"),
    ("installations", "tenant_read", "SELECT", "id IN (SELECT warden_installations())"),
    ("repos", "tenant_read", "SELECT", VISIBLE),
    ("repos", "tenant_update", "UPDATE", VISIBLE),
    ("upgrade_jobs", "tenant_read", "SELECT", VISIBLE),
    ("jobs", "tenant_read", "SELECT", "id IN (SELECT job_id FROM upgrade_jobs)"),
    ("approvals", "tenant_read", "SELECT", VIA_JOB),
    ("approvals", "tenant_update", "UPDATE", VIA_JOB),
    ("audit_log", "tenant_read", "SELECT", VIA_JOB),
    ("sandbox_sessions", "tenant_read", "SELECT", VIA_JOB),
    ("workspace_files", "tenant_read", "SELECT", VIA_JOB),
]
TABLES = sorted({t for t, *_ in POLICIES})
UPDATABLE = {
    "repos": "enabled, preset, updated_at",
    "approvals": "status, decided_by, note, decided_at",
}


def upgrade() -> None:
    op.add_column("upgrade_jobs", sa.Column("repo_id", sa.BigInteger(), nullable=True))
    op.create_foreign_key(
        "fk_upgrade_jobs_repo_id", "upgrade_jobs", "repos", ["repo_id"], ["id"], ondelete="SET NULL"
    )
    op.create_index("ix_upgrade_jobs_installation_id", "upgrade_jobs", ["installation_id"])
    op.create_index("ix_upgrade_jobs_repo_id", "upgrade_jobs", ["repo_id"])
    op.execute(
        "UPDATE upgrade_jobs u SET repo_id = r.id FROM repos r "
        "WHERE lower(r.full_name) = lower(u.repo)"
    )
    op.add_column("approvals", sa.Column("summary", sa.Text(), server_default="", nullable=False))
    op.add_column("approvals", sa.Column("expires_at", sa.DateTime(timezone=True), nullable=True))
    # Approvals opened before 3.6 waited D-25's three days.
    op.execute("UPDATE approvals SET expires_at = created_at + interval '3 days'")
    for name, kind in (("llm_requests", sa.Integer()), ("tokens", sa.BigInteger())):
        op.add_column("jobs", sa.Column(name, kind, server_default="0", nullable=False))
    op.add_column("jobs", sa.Column("steps", sa.Integer(), server_default="0", nullable=False))

    # --- row-level security (the second guard) ---------------------------------------------------
    # Roles are cluster-wide: create once, then make sure the app's role may SET ROLE to it
    # (Postgres 16 gives a CREATEROLE creator ADMIN but not SET on the roles it creates).
    op.execute(f"""
        DO $$
        BEGIN
          IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = '{ROLE}') THEN
            CREATE ROLE {ROLE} NOLOGIN NOINHERIT;
          END IF;
          IF current_setting('server_version_num')::int >= 160000 THEN
            EXECUTE 'GRANT {ROLE} TO CURRENT_USER WITH SET TRUE';
          ELSE
            EXECUTE 'GRANT {ROLE} TO CURRENT_USER';
          END IF;
        END $$
    """)  # noqa: S608  (constants only)
    op.execute("""
        CREATE FUNCTION warden_account() RETURNS bigint LANGUAGE sql STABLE AS $$
          SELECT NULLIF(current_setting('warden.account_id', true), '')::bigint
        $$
    """)
    op.execute("""
        CREATE FUNCTION warden_installations() RETURNS SETOF bigint LANGUAGE sql STABLE AS $$
          SELECT installation_id FROM account_installations WHERE account_id = warden_account()
        $$
    """)
    op.execute(f"GRANT USAGE ON SCHEMA public TO {ROLE}")
    for table in TABLES:
        op.execute(f"GRANT SELECT ON {table} TO {ROLE}")
        op.execute(f"ALTER TABLE {table} ENABLE ROW LEVEL SECURITY")
    for table, columns in UPDATABLE.items():
        op.execute(f"GRANT UPDATE ({columns}) ON {table} TO {ROLE}")
    for table, name, command, predicate in POLICIES:
        check = f" WITH CHECK ({predicate})" if command == "UPDATE" else ""
        op.execute(
            f"CREATE POLICY {name} ON {table} AS PERMISSIVE FOR {command} TO {ROLE} "
            f"USING ({predicate}){check}"
        )


def downgrade() -> None:
    for table, name, _command, _predicate in POLICIES:
        op.execute(f"DROP POLICY IF EXISTS {name} ON {table}")
    for table in TABLES:
        op.execute(f"ALTER TABLE {table} DISABLE ROW LEVEL SECURITY")
        op.execute(f"REVOKE ALL ON {table} FROM {ROLE}")
    op.execute(f"REVOKE USAGE ON SCHEMA public FROM {ROLE}")
    op.execute("DROP FUNCTION IF EXISTS warden_installations()")
    op.execute("DROP FUNCTION IF EXISTS warden_account()")
    # The role itself stays: it is cluster-wide and other databases (tests) may still use it.
    op.drop_column("jobs", "steps")
    op.drop_column("jobs", "tokens")
    op.drop_column("jobs", "llm_requests")
    op.drop_column("approvals", "expires_at")
    op.drop_column("approvals", "summary")
    op.drop_index("ix_upgrade_jobs_repo_id", table_name="upgrade_jobs")
    op.drop_index("ix_upgrade_jobs_installation_id", table_name="upgrade_jobs")
    op.drop_constraint("fk_upgrade_jobs_repo_id", "upgrade_jobs", type_="foreignkey")
    op.drop_column("upgrade_jobs", "repo_id")
