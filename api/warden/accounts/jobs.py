"""Tenant-scoped jobs, steps, audit and approvals for the dashboard (Checkpoint 3.6, D-31).

The only place route handlers get job data from. Every function takes the Viewer: an account sees
the upgrade jobs of its installations (explicit filter, first guard) inside a `warden_tenant`
transaction (row-level security, second guard); the admin sees every job. Another account's job
looks exactly like a job that does not exist.
"""

import json
import re
from datetime import UTC, datetime
from typing import Any, Literal

from dbos import DBOS
from pydantic import BaseModel
from sqlalchemy import Select, func, or_, select, update

from warden.accounts.presets import PRESETS
from warden.accounts.tenant import Viewer, scoped_session, visible_installations
from warden.config import get_settings
from warden.db.models import Approval, AuditLog, Job, UpgradeJob, WorkspaceFile
from warden.db.sandbox import sandbox_usage
from warden.policy.loader import NO_POLICY_HASH
from warden.policy.loader import policy_hash as hash_policy
from warden.upgrade.trigger import bot_of

_URL = re.compile(r"https://github\.com/\S+/pull/\d+")


class StepView(BaseModel):
    step_id: int
    name: str
    started_at: datetime | None
    completed_at: datetime | None
    error: str | None


class AuditView(BaseModel):
    step: int
    actor: str
    action: str
    decision: str | None
    rule_id: str | None
    result: str | None
    ts: datetime


class ApprovalView(BaseModel):
    call_key: str
    job_id: str
    tool: str
    rule_id: str
    reason: str
    summary: str
    request: dict[str, Any]
    status: str
    decided_by: str | None
    note: str | None
    created_at: datetime | None
    decided_at: datetime | None
    expires_at: datetime | None
    repo: str | None = None
    pr_number: int | None = None
    installation_id: int | None = None
    # D-31 amendment: whether this viewer may approve or reject it (write access on the repo).
    can_decide: bool = False


class JobSummary(BaseModel):
    job_id: str
    kind: str | None
    # pending (DBOS has it, no row yet) | starting (triaged, agent not started) | a jobs.status
    status: str
    repo: str | None
    pr_number: int | None
    title: str | None
    packages: str | None
    created_at: datetime | None
    finished_at: datetime | None
    # D-32: why a queued job waits, and when it checks again (None once admitted)
    queue_reason: str | None = None
    queued_until: datetime | None = None


class JobTotals(BaseModel):
    files_changed: list[str]
    last_test_result: str | None
    llm_requests: int
    tokens: int
    steps: int
    sandbox_seconds: float
    sandbox_cost_usd: float
    model: str | None


# Fallback for jobs from before 0017: a job without a committed .warden/policy.yaml hashed its
# repo's preset text, so the hash names the preset (while the preset's text is unchanged).
_PRESET_BY_HASH = {hash_policy(text): name for name, text in PRESETS.items()}


def policy_source(
    h: str | None, stored: str | None = None
) -> Literal["standard", "strict", "file", "none"] | None:
    """The source saved when the job started (0017); older jobs fall back to matching the hash."""
    if stored == "standard" or stored == "strict" or stored == "file" or stored == "none":
        return stored
    if h is None:
        return None
    if h == NO_POLICY_HASH:
        return "none"
    preset = _PRESET_BY_HASH.get(h)
    if preset == "standard":
        return "standard"
    if preset == "strict":
        return "strict"
    return "file"


class JobDetail(JobSummary):
    updated_at: datetime | None
    error: str | None
    policy_hash: str | None
    # Which policy the hash is, in words: a preset's exact text, no policy, or a committed file.
    policy_source: Literal["standard", "strict", "file", "none"] | None = None
    renovate_pr_url: str | None  # the bot's PR (the name predates Dependabot jobs, D-54)
    bot: str | None = None  # D-54: who opened it, "Renovate" or "Dependabot"
    delivered_pr_url: str | None
    steps: list[StepView]
    audit: list[AuditView]
    approvals: list[ApprovalView]
    totals: JobTotals
    # Whether the viewer may decide this job's pending approval (False when none is pending).
    can_decide: bool = False
    installation_id: int | None = None


_LIVE_ROWS = frozenset({"running", "waiting_approval"})
# A job row says "running" until Warden's own code records the end; a workflow cancelled from
# outside (DBOS cancel) or that died for good never gets there, so DBOS has the last word.
_ENDED = {"CANCELLED": "cancelled", "ERROR": "failed", "MAX_RECOVERY_ATTEMPTS_EXCEEDED": "failed"}


def _reconcile[T: JobSummary](rows: list[T]) -> list[T]:
    live = [r.job_id for r in rows if r.status in _LIVE_ROWS]
    if live:
        ended = {
            wf.workflow_id: _ENDED[wf.status]
            for wf in DBOS.list_workflows(workflow_ids=live, load_input=False, load_output=False)
            if wf.status in _ENDED
        }
        for r in rows:
            if r.job_id in ended:
                r.status = ended[r.job_id]
    return rows


def _scope[*Ts](stmt: Select[*Ts], viewer: Viewer) -> Select[*Ts]:
    """The explicit filter (first guard). The statement must involve UpgradeJob."""
    if viewer.account_id is None:
        return stmt
    return stmt.where(UpgradeJob.installation_id.in_(visible_installations(viewer.account_id)))


def _summary(up: UpgradeJob | None, job: Job | None, job_id: str) -> JobSummary:
    return JobSummary(
        job_id=job_id,
        kind=job.kind if job else ("upgrade" if up else None),
        status=job.status if job else ("starting" if up else "pending"),
        repo=up.repo if up else None,
        pr_number=up.pr_number if up else None,
        title=up.title if up else None,
        packages=up.packages if up else None,
        created_at=job.created_at if job else (up.created_at if up else None),
        finished_at=job.finished_at if job else None,
        queue_reason=up.queue_reason if up else None,
        queued_until=up.queued_until if up else None,
    )


def approval_view(row: Approval, up: UpgradeJob | None = None) -> ApprovalView:
    return ApprovalView(
        call_key=row.call_key,
        job_id=row.job_id,
        tool=row.tool,
        rule_id=row.rule_id,
        reason=row.reason,
        summary=row.summary,
        request=json.loads(row.request),
        status=row.status,
        decided_by=row.decided_by,
        note=row.note,
        created_at=row.created_at,
        decided_at=row.decided_at,
        expires_at=row.expires_at,
        repo=up.repo if up else None,
        pr_number=up.pr_number if up else None,
        installation_id=up.installation_id if up else None,
    )


def list_jobs(
    viewer: Viewer, *, status: str | None = None, repo: str | None = None, limit: int = 50
) -> list[JobSummary]:
    """Newest first. Accounts see their upgrade jobs (from triage on); the admin sees all jobs."""
    on = Job.id == UpgradeJob.job_id
    stmt = (
        select(UpgradeJob, Job).select_from(UpgradeJob).join(Job, on, full=True)
        if viewer.admin
        else select(UpgradeJob, Job).select_from(UpgradeJob).outerjoin(Job, on)
    )
    if status == "starting":
        stmt = stmt.where(Job.id.is_(None))
    elif status:
        stmt = stmt.where(Job.status == status)
    if repo:
        stmt = stmt.where(UpgradeJob.repo.ilike(repo))
    stmt = _scope(stmt, viewer).order_by(
        func.coalesce(Job.created_at, UpgradeJob.created_at).desc()
    )
    with scoped_session(viewer) as s:
        rows = s.execute(stmt.limit(limit)).all()
        found = [_summary(up, job, (job.id if job else up.job_id)) for up, job in rows]
    return _reconcile(found)


def _visible(viewer: Viewer, job_id: str) -> Select[UpgradeJob]:
    return _scope(select(UpgradeJob).where(UpgradeJob.job_id == job_id), viewer)


def _delivered_url(audit: list[AuditLog]) -> str | None:
    """The fix PR's URL, from the last successful open_pr."""
    opened = next(
        (a for a in reversed(audit) if a.action == "open_pr" and (a.result or "")[:3] == "ok:"),
        None,
    )
    found = _URL.search(opened.result or "") if opened else None
    return found.group(0) if found else None


def _ms(epoch_ms: int | None) -> datetime | None:
    return datetime.fromtimestamp(epoch_ms / 1000, UTC) if epoch_ms is not None else None


def _steps(job_id: str) -> list[StepView]:
    """Step history comes from DBOS, never duplicated (CLAUDE.md)."""
    return [
        StepView(
            step_id=s["function_id"],
            name=s["function_name"].rsplit(".", 1)[-1],
            started_at=_ms(s["started_at_epoch_ms"]),
            completed_at=_ms(s["completed_at_epoch_ms"]),
            error=repr(s["error"]) if s["error"] is not None else None,
        )
        for s in DBOS.list_workflow_steps(job_id, load_output=False)
    ]


def get_job(viewer: Viewer, job_id: str) -> JobDetail | None:
    """The job page: steps, audit decisions, approvals and totals. None if not visible."""
    with scoped_session(viewer) as s:
        up = s.execute(_visible(viewer, job_id)).scalar_one_or_none()
        if up is None and not viewer.admin:
            return None
        job = s.get(Job, job_id)
        audit = list(
            s.scalars(
                select(AuditLog).where(AuditLog.job_id == job_id).order_by(AuditLog.ts, AuditLog.id)
            )
        )
        files = sorted(s.scalars(select(WorkspaceFile.path).where(WorkspaceFile.job_id == job_id)))
        approvals = list(
            s.scalars(
                select(Approval).where(Approval.job_id == job_id).order_by(Approval.created_at)
            )
        )
    if up is None and job is None and DBOS.get_workflow_status(job_id) is None:
        return None  # the admin asked for a job that does not exist
    settings = get_settings()
    usage = sandbox_usage(settings, job_id)
    tests = next((a.result for a in reversed(audit) if a.action == "run_tests"), None)
    delivered = _delivered_url(audit)
    (base,) = _reconcile([_summary(up, job, job_id)])
    return JobDetail(
        **base.model_dump(),
        updated_at=job.updated_at if job else None,
        error=job.error if job else None,
        policy_hash=job.policy_hash if job else None,
        policy_source=policy_source(
            job.policy_hash if job else None, job.policy_source if job else None
        ),
        renovate_pr_url=f"https://github.com/{up.repo}/pull/{up.pr_number}" if up else None,
        bot=bot_of(up.head_ref) if up else None,
        delivered_pr_url=delivered,
        steps=_steps(job_id),
        audit=[
            AuditView(
                step=a.step,
                actor=a.actor,
                action=a.action,
                decision=a.decision,
                rule_id=a.rule_id,
                result=a.result,
                ts=a.ts,
            )
            for a in audit
        ],
        approvals=[approval_view(r, up) for r in approvals],
        installation_id=up.installation_id if up else None,
        totals=JobTotals(
            files_changed=files,
            last_test_result=tests[:500] if tests else None,
            llm_requests=job.llm_requests if job else 0,
            tokens=job.tokens if job else 0,
            steps=job.steps if job else 0,
            sandbox_seconds=usage.seconds,
            sandbox_cost_usd=usage.cost_usd,
            # D-38: upgrade jobs are pinned to Gemini.
            model=settings.gemini_model if up else None,
        ),
    )


def job_approvals(viewer: Viewer, job_id: str) -> list[ApprovalView] | None:
    """All approvals of one job, oldest first; None if the job is not visible."""
    with scoped_session(viewer) as s:
        up = s.execute(_visible(viewer, job_id)).scalar_one_or_none()
        if up is None and not viewer.admin:
            return None
        rows = s.scalars(
            select(Approval).where(Approval.job_id == job_id).order_by(Approval.created_at)
        ).all()
        return [approval_view(r, up) for r in rows]


def pending_approvals(viewer: Viewer) -> list[ApprovalView]:
    """The inbox: every pending approval the viewer may decide, oldest first."""
    on = UpgradeJob.job_id == Approval.job_id
    stmt = (
        select(Approval, UpgradeJob).outerjoin(UpgradeJob, on)
        if viewer.admin
        else select(Approval, UpgradeJob).join(UpgradeJob, on)
    )
    stmt = _scope(stmt.where(Approval.status == "pending"), viewer).order_by(Approval.created_at)
    with scoped_session(viewer) as s:
        return [approval_view(a, up) for a, up in s.execute(stmt).all()]


def job_target(viewer: Viewer, job_id: str) -> tuple[str, int] | None:
    """(owner/repo, installation_id) of a visible upgrade job: what a decision is checked
    against. None if the viewer cannot see it or it is not an upgrade job."""
    with scoped_session(viewer) as s:
        up = s.execute(_visible(viewer, job_id)).scalar_one_or_none()
        return (up.repo, up.installation_id) if up else None


def job_visible(viewer: Viewer, job_id: str) -> bool:
    if viewer.admin:
        return True
    return job_target(viewer, job_id) is not None


def decide(
    viewer: Viewer, job_id: str, verdict: str, *, by: str, note: str | None
) -> ApprovalView | None:
    """Resolve the job's pending, unexpired approval (the row is the decision, D-25). None if
    there is none the viewer may decide."""
    stmt = (
        update(Approval)
        .where(
            Approval.job_id == job_id,
            Approval.status == "pending",
            or_(Approval.expires_at.is_(None), Approval.expires_at > func.now()),
        )
        .values(status=verdict, decided_by=by[:100], note=note, decided_at=func.now())
        .returning(Approval)
    )
    if viewer.account_id is not None:
        mine = _scope(select(UpgradeJob.job_id), viewer)
        stmt = stmt.where(Approval.job_id.in_(mine))
    with scoped_session(viewer) as s:
        row = s.execute(stmt).scalar_one_or_none()
        return approval_view(row) if row is not None else None


class JobFiles(BaseModel):
    repo: str
    installation_id: int
    head_sha: str
    files: dict[str, str]  # path -> the job's latest content
    delivered_pr_url: str | None


def job_files(viewer: Viewer, job_id: str) -> JobFiles | None:
    """What the job changed (Warden's own record, D-07), for the diff preview."""
    with scoped_session(viewer) as s:
        up = s.execute(_visible(viewer, job_id)).scalar_one_or_none()
        if up is None:
            return None
        rows = s.execute(
            select(WorkspaceFile.path, WorkspaceFile.content).where(WorkspaceFile.job_id == job_id)
        ).all()
        audit = list(
            s.scalars(
                select(AuditLog)
                .where(AuditLog.job_id == job_id, AuditLog.action == "open_pr")
                .order_by(AuditLog.ts, AuditLog.id)
            )
        )
        return JobFiles(
            delivered_pr_url=_delivered_url(audit),
            repo=up.repo,
            installation_id=up.installation_id,
            head_sha=up.head_sha,
            files={path: content for path, content in rows},
        )
