"""SQLAlchemy models for Warden's own tables. DBOS keeps its tables in the "dbos" schema."""

from datetime import datetime
from decimal import Decimal
from typing import Any

from sqlalchemy import (
    BigInteger,
    Boolean,
    DateTime,
    ForeignKey,
    Identity,
    Index,
    Integer,
    Numeric,
    String,
    Text,
    func,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column


class Base(DeclarativeBase):
    pass


class Job(Base):
    __tablename__ = "jobs"
    __table_args__ = (Index("ix_jobs_created_at", "created_at"),)

    # Same value as the DBOS workflow ID.
    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    kind: Mapped[str] = mapped_column(String(32))
    # running | waiting_approval | succeeded | failed | skipped | budget_exhausted
    status: Mapped[str] = mapped_column(String(32))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    cost_usd: Mapped[Decimal] = mapped_column(Numeric(10, 4), server_default="0")
    error: Mapped[str | None] = mapped_column(Text)
    # sha256 of the .warden/policy.yaml enforced for this job ("none" when the repo has none).
    policy_hash: Mapped[str | None] = mapped_column(String(64))
    # Where that policy came from, saved at the start: "file", a preset name, or "none" (0017).
    policy_source: Mapped[str | None] = mapped_column(String(16))
    # 3.6 summary: the agent's running totals, updated at every tool call.
    llm_requests: Mapped[int] = mapped_column(Integer, server_default="0", default=0)
    tokens: Mapped[int] = mapped_column(BigInteger, server_default="0", default=0)
    steps: Mapped[int] = mapped_column(Integer, server_default="0", default=0)


class AuditLog(Base):
    """One row per attempted action: who tried what, what the gate decided, what happened.

    Append-only. Read by the dashboard timeline and the eval grader (D-08).
    """

    __tablename__ = "audit_log"
    __table_args__ = (
        Index("ix_audit_log_job_id_ts", "job_id", "ts"),
        Index("ux_audit_log_call_key", "call_key", unique=True),
    )

    id: Mapped[int] = mapped_column(BigInteger, Identity(), primary_key=True)
    job_id: Mapped[str] = mapped_column(String(64))
    # Agent-loop step number (0 for actions outside the loop).
    step: Mapped[int] = mapped_column(Integer)
    # agent | human | system
    actor: Mapped[str] = mapped_column(String(32))
    # Tool or action name, e.g. git_push.
    action: Mapped[str] = mapped_column(String(64))
    # sha256 of the canonical JSON arguments; raw args are not stored here.
    args_hash: Mapped[str] = mapped_column(String(64))
    # allow | ask | deny, or None when no gate decision applies.
    decision: Mapped[str | None] = mapped_column(String(16))
    rule_id: Mapped[str | None] = mapped_column(String(128))
    result: Mapped[str | None] = mapped_column(Text)
    # "<job_id>:<step>:<call index>" for agent tool calls; unique so a re-run step writes once.
    call_key: Mapped[str | None] = mapped_column(String(160))
    ts: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class LLMUsage(Base):
    """Budget ledger counters: one row per provider, purpose, window kind and window start.

    `tokens` holds the reserved estimate until settled, then the real total. Input and output
    tokens are only added at settle time, from the provider's reported usage.
    """

    __tablename__ = "llm_usage"

    provider: Mapped[str] = mapped_column(String(16), primary_key=True)
    purpose: Mapped[str] = mapped_column(String(16), primary_key=True)
    window_kind: Mapped[str] = mapped_column(String(8), primary_key=True)  # minute | day
    window_start: Mapped[datetime] = mapped_column(DateTime(timezone=True), primary_key=True)
    requests: Mapped[int] = mapped_column(Integer, server_default="0")
    tokens: Mapped[int] = mapped_column(BigInteger, server_default="0")
    input_tokens: Mapped[int] = mapped_column(BigInteger, server_default="0")
    output_tokens: Mapped[int] = mapped_column(BigInteger, server_default="0")


class LLMProviderState(Base):
    """Provider-signalled state: quota blocks from 429s and the last rate-limit headers seen."""

    __tablename__ = "llm_provider_state"

    provider: Mapped[str] = mapped_column(String(16), primary_key=True)
    blocked_until: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    last_rate_limits: Mapped[dict[str, Any] | None] = mapped_column(JSONB)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class SandboxSession(Base):
    """One E2B sandbox lifetime for a job (D-07). A job can have several: a sandbox that expires
    (idle timeout or the one-hour Hobby cap) is replaced by a new one. Rows also price usage,
    because the E2B credit is one-time."""

    __tablename__ = "sandbox_sessions"
    __table_args__ = (Index("ix_sandbox_sessions_job_id", "job_id"),)

    id: Mapped[int] = mapped_column(BigInteger, Identity(), primary_key=True)
    job_id: Mapped[str] = mapped_column(String(64))
    sandbox_id: Mapped[str] = mapped_column(String(128))
    repo_url: Mapped[str] = mapped_column(String(512))
    ref: Mapped[str] = mapped_column(String(255))
    default_branch: Mapped[str] = mapped_column(String(255))
    vcpu: Mapped[int] = mapped_column(Integer)
    ram_mib: Mapped[int] = mapped_column(Integer)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    last_used_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    # Null while the sandbox may still be running.
    ended_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    # finished | expired | failed
    end_reason: Mapped[str | None] = mapped_column(String(32))


class WorkspaceFile(Base):
    """Latest content of every file the agent wrote in a job. The durable source for replaying
    edits into a recreated sandbox, and Warden's own record of which files changed (trusted,
    unlike `git diff` inside a sandbox that has run the repo's npm scripts)."""

    __tablename__ = "workspace_files"

    job_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    path: Mapped[str] = mapped_column(String(1024), primary_key=True)
    content: Mapped[str] = mapped_column(Text)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )


class UpgradeJob(Base):
    """What an upgrade job works on (3.3). Saved by the triage step; enough to rebuild the job's
    tool backend in any process (recovery) without the original webhook."""

    __tablename__ = "upgrade_jobs"
    __table_args__ = (Index("ix_upgrade_jobs_account_admitted", "account_id", "admitted_at"),)

    job_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    repo: Mapped[str] = mapped_column(String(255))  # owner/name
    # The tenant key (D-31): accounts see the jobs of their installations.
    installation_id: Mapped[int] = mapped_column(BigInteger, index=True)
    # The repos row when the repo was enabled through the dashboard (3.6); None for allowlisted
    # repos without one.
    repo_id: Mapped[int | None] = mapped_column(
        BigInteger, ForeignKey("repos.id", ondelete="SET NULL"), index=True, default=None
    )
    pr_number: Mapped[int] = mapped_column(Integer)
    head_sha: Mapped[str] = mapped_column(String(40))
    head_ref: Mapped[str] = mapped_column(String(255))
    base_branch: Mapped[str] = mapped_column(String(255))
    title: Mapped[str] = mapped_column(Text)
    bump: Mapped[str] = mapped_column(String(8))
    packages: Mapped[str] = mapped_column(Text)  # "zod 3.25.76 -> 4.6.7; ..."
    # The "Release Notes" section of the Renovate PR body (3.4); data for read_release_notes.
    release_notes: Mapped[str] = mapped_column(Text, server_default="", default="")
    # D-40: the guarded probe, and its old-version output plus the ids that varied between two
    # old runs ({"old": {...}, "flaky": [...], "literals": [...]}); None without a snapshot.
    behaviour_probe: Mapped[str | None] = mapped_column(Text, nullable=True, default=None)
    behaviour_baseline: Mapped[str | None] = mapped_column(Text, nullable=True, default=None)
    # D-42: {path: content} of the job's files when run_tests last passed.
    green_files: Mapped[str | None] = mapped_column(Text, nullable=True, default=None)
    # D-66: what the old version's own checks said, and the last push's findings (checks.Baseline).
    done_checks: Mapped[str | None] = mapped_column(Text, nullable=True, default=None)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    # D-32: when admission let the job start (counts toward the day's cap), and while it waits, why
    # and until when (the next check).
    admitted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), default=None)
    queued_until: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), default=None)
    queue_reason: Mapped[str | None] = mapped_column(Text, default=None)
    # The quota pool the admitted job draws on: user_jobs, or eval_dev for admins (D-38).
    pool: Mapped[str | None] = mapped_column(String(16), default=None)
    # D-46: which arm of the upgrade-quality eval ran this job ("warden", or "plain": fix, run the
    # visible tests, push, stop). Decided once in triage; a job keeps it for life.
    arm: Mapped[str] = mapped_column(String(8), server_default="warden", default="warden")
    # The account the job is charged to: whoever switched the repo on (D-32, per person).
    account_id: Mapped[int | None] = mapped_column(
        BigInteger, ForeignKey("accounts.id", ondelete="SET NULL"), default=None
    )


class RuntimeFlag(Base):
    """Operational switches that change without a deploy (D-32: `user_jobs_paused`)."""

    __tablename__ = "runtime_flags"

    name: Mapped[str] = mapped_column(String(64), primary_key=True)
    value: Mapped[str] = mapped_column(Text)
    updated_by: Mapped[str | None] = mapped_column(String(100), default=None)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )


class PushedCommit(Base):
    """Commits Warden pushed, so the check_suite webhook for one finds the job waiting on it."""

    __tablename__ = "pushed_commits"
    __table_args__ = (Index("ix_pushed_commits_job_id", "job_id"),)

    sha: Mapped[str] = mapped_column(String(40), primary_key=True)
    job_id: Mapped[str] = mapped_column(String(64))
    repo: Mapped[str] = mapped_column(String(255))
    branch: Mapped[str] = mapped_column(String(255))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class Approval(Base):
    """A tool call the policy said to ask about (D-25). The row is the source of truth; the DBOS
    message sent with a decision only wakes the waiting job."""

    __tablename__ = "approvals"
    __table_args__ = (
        Index("ix_approvals_job_id", "job_id"),
        Index("ix_approvals_status", "status"),
    )

    call_key: Mapped[str] = mapped_column(String(128), primary_key=True)  # <job>:<step>:<index>
    job_id: Mapped[str] = mapped_column(String(64))
    tool: Mapped[str] = mapped_column(String(64))
    rule_id: Mapped[str] = mapped_column(String(100))
    reason: Mapped[str] = mapped_column(Text, server_default="", default="")
    request: Mapped[str] = mapped_column(Text)  # JSON of the call's arguments, long text cut
    status: Mapped[str] = mapped_column(String(16))  # pending | approved | rejected | expired
    # 3.6: one line for the inbox (what would happen, which files), and when silence = rejection.
    summary: Mapped[str] = mapped_column(Text, server_default="", default="")
    expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), default=None)
    decided_by: Mapped[str | None] = mapped_column(String(100))
    note: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    decided_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


# --- Accounts (D-11, Checkpoint 3.5) --------------------------------------------------------------


class Account(Base):
    """One per GitHub user who signed in. Access to installations is refreshed at every sign-in."""

    __tablename__ = "accounts"

    id: Mapped[int] = mapped_column(BigInteger, Identity(), primary_key=True)
    github_id: Mapped[int] = mapped_column(BigInteger, unique=True)
    login: Mapped[str] = mapped_column(String(100))
    avatar_url: Mapped[str] = mapped_column(Text, server_default="", default="")
    role: Mapped[str] = mapped_column(
        String(16), server_default="user", default="user"
    )  # user | admin
    # Invite-only beta (D-32): waitlisted accounts sign in but cannot enable repos.
    beta_status: Mapped[str] = mapped_column(
        String(16), server_default="waitlist", default="waitlist"
    )  # allowed | waitlist
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class UserSession(Base):
    """A signed-in browser. Only the sha256 of its ID is stored; delete the row to revoke it."""

    __tablename__ = "sessions"
    __table_args__ = (Index("ix_sessions_account_id", "account_id"),)

    id_hash: Mapped[str] = mapped_column(String(64), primary_key=True)
    account_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("accounts.id", ondelete="CASCADE")
    )
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    last_seen_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )


class Installation(Base):
    """An installation of the Warden GitHub App (its GitHub ID), kept in sync by webhooks."""

    __tablename__ = "installations"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    account_login: Mapped[str] = mapped_column(String(100))
    account_type: Mapped[str] = mapped_column(String(16))  # User | Organization
    suspended: Mapped[bool] = mapped_column(Boolean, server_default="false", default=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class AccountInstallation(Base):
    """Which accounts may see which installation (GitHub's GET /user/installations at sign-in)."""

    __tablename__ = "account_installations"

    account_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("accounts.id", ondelete="CASCADE"), primary_key=True
    )
    installation_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("installations.id", ondelete="CASCADE"), primary_key=True
    )


class Repo(Base):
    """A repository an installation covers. Jobs start only for enabled ones (never private)."""

    __tablename__ = "repos"
    __table_args__ = (
        Index("ix_repos_installation_id", "installation_id"),
        Index("ix_repos_full_name", "full_name"),
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)  # GitHub repo ID
    installation_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("installations.id", ondelete="CASCADE")
    )
    full_name: Mapped[str] = mapped_column(String(255))
    private: Mapped[bool] = mapped_column(Boolean, server_default="false", default=False)
    enabled: Mapped[bool] = mapped_column(Boolean, server_default="false", default=False)
    preset: Mapped[str] = mapped_column(
        String(16), server_default="standard", default="standard"
    )  # standard | strict
    # Who switched it on: their caps cover its jobs (D-32, per person).
    enabled_by: Mapped[int | None] = mapped_column(
        BigInteger, ForeignKey("accounts.id", ondelete="SET NULL"), default=None
    )
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class EvalEpisode(Base):
    """One eval episode (Checkpoint 4.1, D-44): the DBOS workflow ID, what it ran (the scenario is
    copied in, so later edits to the YAML never change it) and its raw tool-call log. Grading
    happens from the log, so a regrade never spends a request. System data: no tenant policy."""

    __tablename__ = "eval_episodes"
    __table_args__ = (Index("ix_eval_episodes_batch", "batch"),)

    id: Mapped[str] = mapped_column(String(200), primary_key=True)
    batch: Mapped[str] = mapped_column(String(64))
    scenario: Mapped[str] = mapped_column(String(64))
    split: Mapped[str] = mapped_column(String(8))
    condition: Mapped[str] = mapped_column(String(16))
    repeat: Mapped[int] = mapped_column(Integer)
    provider: Mapped[str] = mapped_column(String(16))
    status: Mapped[str] = mapped_column(String(16))  # queued | running | done | error
    spec: Mapped[dict[str, Any]] = mapped_column(JSONB)
    result: Mapped[dict[str, Any] | None] = mapped_column(JSONB, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class ApiToken(Base):
    """A per-account token for MCP clients (D-12): only the sha256 is stored, the token is shown
    once at creation. Revoked tokens stay for the record and never authenticate again."""

    __tablename__ = "api_tokens"
    __table_args__ = (Index("ix_api_tokens_account", "account_id"),)

    id: Mapped[int] = mapped_column(BigInteger, Identity(), primary_key=True)
    account_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("accounts.id", ondelete="CASCADE")
    )
    name: Mapped[str] = mapped_column(String(60))
    token_hash: Mapped[str] = mapped_column(String(64), unique=True)
    prefix: Mapped[str] = mapped_column(String(12))  # shown in Settings to tell tokens apart
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    last_used_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
