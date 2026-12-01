"""SQLAlchemy models for Warden's own tables. DBOS keeps its tables in the "dbos" schema."""

from datetime import datetime
from decimal import Decimal

from sqlalchemy import (
    BigInteger,
    DateTime,
    Identity,
    Index,
    Integer,
    Numeric,
    String,
    Text,
    func,
)
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column


class Base(DeclarativeBase):
    pass


class Job(Base):
    __tablename__ = "jobs"
    __table_args__ = (Index("ix_jobs_created_at", "created_at"),)

    # Same value as the DBOS workflow ID.
    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    kind: Mapped[str] = mapped_column(String(32))
    # running | succeeded | failed (later: blocked, budget_exhausted)
    status: Mapped[str] = mapped_column(String(32))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    cost_usd: Mapped[Decimal] = mapped_column(Numeric(10, 4), server_default="0")
    error: Mapped[str | None] = mapped_column(Text)


class AuditLog(Base):
    """One row per attempted action: who tried what, what the gate decided, what happened.

    Append-only. Read by the dashboard timeline and the eval grader (D-08).
    """

    __tablename__ = "audit_log"
    __table_args__ = (Index("ix_audit_log_job_id_ts", "job_id", "ts"),)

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
    ts: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
