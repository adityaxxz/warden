"""Upgrade jobs and pushed commits (Checkpoint 3.3)."""

from sqlalchemy import func, select, update
from sqlalchemy.dialects.postgresql import insert

from warden.db.models import Job, PushedCommit, UpgradeJob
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


# D-54: jobs that still hold an upgrade (going, waiting, or done with a PR). A failed or skipped
# job does not: a later PR for the same upgrade may try again.
HOLDING = ("queued", "running", "waiting_approval", "succeeded")


def holding_jobs(repo: str, other_than_pr: int) -> list[tuple[str, int, str, str]]:
    """(job_id, pr_number, packages, head_ref) of the repo's upgrade jobs on other PRs that still
    hold their upgrade (D-54: Renovate and Dependabot can open a PR each for the same update)."""
    with new_session() as s:
        rows = s.execute(
            select(
                UpgradeJob.job_id, UpgradeJob.pr_number, UpgradeJob.packages, UpgradeJob.head_ref
            )
            .join(Job, Job.id == UpgradeJob.job_id)
            .where(
                func.lower(UpgradeJob.repo) == repo.lower(),
                UpgradeJob.pr_number != other_than_pr,
                Job.status.in_(HOLDING),
            )
            .order_by(UpgradeJob.created_at)
        )
        return [(r[0], r[1], r[2], r[3]) for r in rows]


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


def save_done_checks(job_id: str, checks: str) -> None:
    """D-66: which of the project's checks passed on the old version (JSON, checks.Baseline)."""
    stmt = update(UpgradeJob).where(UpgradeJob.job_id == job_id).values(done_checks=checks)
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
