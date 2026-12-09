"""Job and approval APIs for the dashboard (Checkpoint 3.6) and for admin scripts.

A signed-in account sees and decides only its installations' jobs; anything else is 404, the same
as a job that does not exist. The bearer key (D-20) stays for admin scripts and sees every job.
All data comes from the tenant data layer (`warden/accounts/jobs.py`).
"""

import logging
from typing import Annotated, Literal

from dbos import DBOS
from fastapi import APIRouter, HTTPException, Query
from pydantic import BaseModel, Field

from warden.accounts import jobs, permissions
from warden.accounts.diffs import FileDiff, file_diffs
from warden.accounts.jobs import ApprovalView, JobDetail, JobSummary
from warden.accounts.tenant import Viewer
from warden.agent.loop import approval_topic
from warden.auth.guards import CurrentViewer
from warden.integrations.github_app import GitHubError

log = logging.getLogger(__name__)
router = APIRouter()

NOT_FOUND = "job not found"


def _shown_may_decide(viewer: Viewer, repo: str | None, installation_id: int | None) -> bool:
    """For the buttons only (cached 60 s); the decision itself always asks GitHub again."""
    if viewer.admin:
        return True
    if repo is None or installation_id is None:
        return False
    try:
        return permissions.may_decide(viewer.login, repo, installation_id, fresh=False)
    except GitHubError:
        log.warning("role lookup failed", extra={"repo": repo})
        return False


class DecisionRequest(BaseModel):
    # Admin scripts name who decided; for a signed-in account it is always its GitHub login.
    by: str = Field(default="owner", min_length=1, max_length=100)
    note: str | None = Field(default=None, max_length=2_000)


@router.get("/jobs")
def list_jobs(
    viewer: CurrentViewer,
    status: str | None = None,
    repo: str | None = None,
    limit: Annotated[int, Query(ge=1, le=200)] = 50,
) -> list[JobSummary]:
    return jobs.list_jobs(viewer, status=status, repo=repo, limit=limit)


@router.get("/jobs/{job_id}")
def read_job(job_id: str, viewer: CurrentViewer) -> JobDetail:
    """The job page; the dashboard polls it every few seconds while the job runs."""
    detail = jobs.get_job(viewer, job_id)
    if detail is None:
        raise HTTPException(404, NOT_FOUND)
    if any(a.status == "pending" for a in detail.approvals):
        detail.can_decide = _shown_may_decide(viewer, detail.repo, detail.installation_id)
    return detail


class DiffView(BaseModel):
    files: list[FileDiff]
    full_diff_url: str | None


@router.get("/jobs/{job_id}/diff")
def job_diff(job_id: str, viewer: CurrentViewer) -> DiffView:
    """The job page's Changes section: per-file previews; the full diff lives on the fix PR."""
    files = jobs.job_files(viewer, job_id)
    if files is None:
        raise HTTPException(404, NOT_FOUND)
    try:
        previews = file_diffs(files)
    except GitHubError as e:
        raise HTTPException(
            503, "GitHub is unreachable; the changes will show when it is back"
        ) from e
    pr = files.delivered_pr_url
    return DiffView(files=previews, full_diff_url=f"{pr}/files" if pr else None)


@router.get("/jobs/{job_id}/approvals")
def job_approvals(job_id: str, viewer: CurrentViewer) -> list[ApprovalView]:
    rows = jobs.job_approvals(viewer, job_id)
    if rows is None:
        raise HTTPException(404, NOT_FOUND)
    return rows


@router.get("/approvals")
def pending_approvals(viewer: CurrentViewer) -> list[ApprovalView]:
    rows = jobs.pending_approvals(viewer)
    for row in rows:
        row.can_decide = _shown_may_decide(viewer, row.repo, row.installation_id)
    return rows


def _decide(
    job_id: str,
    verdict: Literal["approved", "rejected"],
    req: DecisionRequest | None,
    viewer: CurrentViewer,
) -> ApprovalView:
    req = req or DecisionRequest()
    if not viewer.admin:
        target = jobs.job_target(viewer, job_id)
        if target is None:
            raise HTTPException(404, NOT_FOUND)
        repo, installation_id = target
        try:  # D-31 amendment: asked live, at the moment of the decision
            role = permissions.role(viewer.login, repo, installation_id, fresh=True)
        except GitHubError as e:
            log.warning("role lookup failed", extra={"repo": repo, "status": e.status})
            raise HTTPException(
                503, "GitHub could not confirm your access to this repository; try again"
            ) from e
        if role not in permissions.DECIDERS:
            raise HTTPException(
                403,
                f"You need write access to {repo} to approve or reject Warden's actions "
                f"(GitHub says your access is: {role}).",
            )
    by = req.by if viewer.admin else viewer.login
    row = jobs.decide(viewer, job_id, verdict, by=by, note=req.note)
    if row is None:
        raise HTTPException(404, "this job has no pending approval")
    # The row is the decision; the message only wakes the job (deduplicated per approval).
    DBOS.send(
        job_id,
        {"status": verdict},
        approval_topic(row.call_key),
        idempotency_key=f"approval:{row.call_key}",
    )
    log.info("approval decided", extra={"job_id": job_id, "status": verdict, "by": by})
    return row


@router.post("/jobs/{job_id}/approve")
def approve(job_id: str, viewer: CurrentViewer, req: DecisionRequest | None = None) -> ApprovalView:
    return _decide(job_id, "approved", req, viewer)


@router.post("/jobs/{job_id}/reject")
def reject(job_id: str, viewer: CurrentViewer, req: DecisionRequest | None = None) -> ApprovalView:
    return _decide(job_id, "rejected", req, viewer)
