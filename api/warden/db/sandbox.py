"""Sandbox sessions and workspace files (D-07)."""

from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

from sqlalchemy import delete, select
from sqlalchemy.dialects.postgresql import insert

from warden.config import Settings
from warden.db.models import SandboxSession, WorkspaceFile
from warden.db.session import new_session


def _now() -> datetime:
    return datetime.now(UTC)


def start_session(
    *,
    job_id: str,
    sandbox_id: str,
    repo_url: str,
    ref: str,
    default_branch: str,
    vcpu: int,
    ram_mib: int,
) -> int:
    now = _now()
    row = SandboxSession(
        job_id=job_id,
        sandbox_id=sandbox_id,
        repo_url=repo_url,
        ref=ref,
        default_branch=default_branch,
        vcpu=vcpu,
        ram_mib=ram_mib,
        created_at=now,
        last_used_at=now,
    )
    with new_session() as s:
        s.add(row)
        s.commit()
        return row.id


def active_session(job_id: str) -> SandboxSession | None:
    """The job's sandbox that may still be running (newest first)."""
    with new_session() as s:
        return s.scalars(
            select(SandboxSession)
            .where(SandboxSession.job_id == job_id, SandboxSession.ended_at.is_(None))
            .order_by(SandboxSession.id.desc())
            .limit(1)
        ).first()


def latest_session(job_id: str) -> SandboxSession | None:
    with new_session() as s:
        return s.scalars(
            select(SandboxSession)
            .where(SandboxSession.job_id == job_id)
            .order_by(SandboxSession.id.desc())
            .limit(1)
        ).first()


def touch_session(session_id: int) -> None:
    with new_session() as s:
        row = s.get(SandboxSession, session_id)
        if row is not None and row.ended_at is None:
            row.last_used_at = _now()
            s.commit()


def end_session(session_id: int, reason: str, settings: Settings) -> None:
    """Close a session. The billed end is never later than the idle timeout after the last call
    or the session cap: every call resets E2B's timeout, so a sandbox nobody uses stops on its own.
    (Before this, a job that waited 9 hours for approval was booked as 9 sandbox hours, run 8.)"""
    with new_session() as s:
        row = s.get(SandboxSession, session_id)
        if row is None or row.ended_at is not None:
            return
        row.ended_at = min(
            row.last_used_at + timedelta(seconds=settings.sandbox_idle_timeout_s),
            row.created_at + timedelta(seconds=settings.sandbox_max_session_s),
            _now(),
        )
        row.end_reason = reason
        s.commit()


def save_workspace_file(job_id: str, path: str, content: str) -> None:
    stmt = insert(WorkspaceFile).values(job_id=job_id, path=path, content=content)
    stmt = stmt.on_conflict_do_update(
        index_elements=[WorkspaceFile.job_id, WorkspaceFile.path],
        set_={"content": stmt.excluded.content, "updated_at": _now()},
    )
    with new_session() as s:
        s.execute(stmt)
        s.commit()


def forget_workspace_file(job_id: str, path: str) -> None:
    """D-42: drop a written file from the record (restoring an earlier state)."""
    with new_session() as s, s.begin():
        s.execute(
            delete(WorkspaceFile).where(WorkspaceFile.job_id == job_id, WorkspaceFile.path == path)
        )


def workspace_files(job_id: str) -> dict[str, str]:
    with new_session() as s:
        rows = s.execute(
            select(WorkspaceFile.path, WorkspaceFile.content)
            .where(WorkspaceFile.job_id == job_id)
            .order_by(WorkspaceFile.path)
        ).all()
    return {path: content for path, content in rows}


@dataclass(frozen=True)
class SandboxUsage:
    sessions: int
    seconds: float
    cost_usd: float


def sandbox_usage(settings: Settings, job_id: str | None = None) -> SandboxUsage:
    """Sandbox time and estimated cost, for one job or for all jobs (the credit is one-time).
    Sessions still open are counted up to now, but never past the idle timeout after their last
    call (E2B has stopped them by then)."""
    query = select(SandboxSession)
    if job_id is not None:
        query = query.where(SandboxSession.job_id == job_id)
    with new_session() as s:
        rows = s.scalars(query).all()
    now = _now()
    seconds = cost = 0.0
    for r in rows:
        end = r.ended_at or min(
            now,
            r.last_used_at + timedelta(seconds=settings.sandbox_idle_timeout_s),
            r.created_at + timedelta(seconds=settings.sandbox_max_session_s),
        )
        secs = max(0.0, (end - r.created_at).total_seconds())
        seconds += secs
        cost += secs * (
            r.vcpu * settings.e2b_usd_per_vcpu_second
            + r.ram_mib / 1024 * settings.e2b_usd_per_gib_second
        )
    return SandboxUsage(sessions=len(rows), seconds=round(seconds, 1), cost_usd=round(cost, 4))
