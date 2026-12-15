"""Job row persistence. Every write is idempotent so DBOS step retries are safe."""

from collections.abc import Mapping

from sqlalchemy import func, update
from sqlalchemy.dialects.postgresql import insert

from warden.db.models import Job
from warden.db.session import new_session


def record_job_started(job_id: str, kind: str) -> None:
    with new_session() as s, s.begin():
        s.execute(
            insert(Job)
            .values(id=job_id, kind=kind, status="running")
            .on_conflict_do_nothing(index_elements=[Job.id])
        )


def record_job_finished(job_id: str, status: str, error: str | None = None) -> None:
    with new_session() as s, s.begin():
        s.execute(
            update(Job)
            .where(Job.id == job_id)
            .values(status=status, error=error, finished_at=func.now(), updated_at=func.now())
        )


def record_job_status(job_id: str, status: str) -> None:
    """Interim status of a running job (running | waiting_approval)."""
    with new_session() as s, s.begin():
        s.execute(
            update(Job).where(Job.id == job_id, Job.finished_at.is_(None)).values(status=status)
        )


def record_policy_hash(job_id: str, policy_hash: str, policy_source: str | None = None) -> None:
    with new_session() as s, s.begin():
        s.execute(
            update(Job)
            .where(Job.id == job_id)
            .values(policy_hash=policy_hash, policy_source=policy_source)
        )


def get_job(job_id: str) -> Job | None:
    with new_session() as s:
        return s.get(Job, job_id)


def record_job_stats(job_id: str, stats: Mapping[str, object]) -> None:
    """3.6 summary: the agent's running totals (never lowered by a replayed older step)."""

    def num(key: str) -> int:
        value = stats.get(key)
        return value if isinstance(value, int) else 0

    with new_session() as s, s.begin():
        s.execute(
            update(Job)
            .where(Job.id == job_id)
            .values(
                steps=func.greatest(Job.steps, num("steps")),
                llm_requests=func.greatest(Job.llm_requests, num("llm_requests")),
                tokens=func.greatest(Job.tokens, num("tokens")),
            )
        )
