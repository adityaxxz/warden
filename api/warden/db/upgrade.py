"""Upgrade jobs and pushed commits (Checkpoint 3.3)."""

from sqlalchemy import select, update
from sqlalchemy.dialects.postgresql import insert

from warden.db.models import PushedCommit, UpgradeJob
from warden.db.session import new_session


def save_upgrade_job(job: UpgradeJob) -> None:
    """Insert once; a re-run triage step finds the row already there."""
    # Unset attributes are None before a flush; leave those to the column's server default.
    columns = [c.name for c in UpgradeJob.__table__.columns]
    values = {name: v for name in columns if (v := getattr(job, name)) is not None}
    with new_session() as s, s.begin():
        s.execute(insert(UpgradeJob).values(**values).on_conflict_do_nothing())


def get_upgrade_job(job_id: str) -> UpgradeJob | None:
    with new_session() as s:
        return s.get(UpgradeJob, job_id)


def save_behaviour(job_id: str, probe: str, baseline: str) -> None:
    """D-40: the job's probe and its old-version baseline, for check_behaviour in any process."""
    stmt = (
        update(UpgradeJob)
        .where(UpgradeJob.job_id == job_id)
        .values(behaviour_probe=probe, behaviour_baseline=baseline)
    )
    with new_session() as s, s.begin():
        s.execute(stmt)


def save_green(job_id: str, files: str) -> None:
    """D-42: the job's files (JSON) at the latest passing run_tests."""
    stmt = update(UpgradeJob).where(UpgradeJob.job_id == job_id).values(green_files=files)
    with new_session() as s, s.begin():
        s.execute(stmt)


def record_push(*, sha: str, job_id: str, repo: str, branch: str) -> None:
    stmt = insert(PushedCommit).values(sha=sha, job_id=job_id, repo=repo, branch=branch)
    with new_session() as s, s.begin():
        s.execute(stmt.on_conflict_do_nothing(index_elements=[PushedCommit.sha]))


def job_for_commit(sha: str) -> str | None:
    with new_session() as s:
        row = s.get(PushedCommit, sha)
        return row.job_id if row else None


def latest_push(job_id: str, branch: str) -> str | None:
    with new_session() as s:
        return s.scalars(
            select(PushedCommit.sha)
            .where(PushedCommit.job_id == job_id, PushedCommit.branch == branch)
            .order_by(PushedCommit.created_at.desc())
            .limit(1)
        ).first()
