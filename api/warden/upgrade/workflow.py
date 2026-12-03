"""The upgrade workflow (3.3): triage a Renovate PR, then run the agent job on it.

Started by the webhook with a deterministic workflow ID (`upgrade_job_id`), so a redelivered or
duplicated event cannot start a second job for the same PR commit. The triage step does the API
calls the webhook avoids (so GitHub gets its 202 fast and nothing is lost if GitHub's API hiccups:
the step is durable). The agent job then runs in this same workflow, so job ID == workflow ID.

The job's tool backend is rebuilt from `upgrade_jobs` by `upgrade_backend`, in whichever process
runs or recovers the job.
"""

import logging
import threading
from typing import Any

from dbos import DBOS
from pydantic import BaseModel

from warden.agent.loop import AgentTask, run_agent_job
from warden.config import get_settings
from warden.db import upgrade as upgrade_db
from warden.db.jobs import record_job_finished, record_job_started
from warden.db.models import UpgradeJob
from warden.integrations.e2b_sandbox import E2BProvider, SandboxProvider
from warden.integrations.github_app import GitHubApp
from warden.observability.logging import bind_job_id
from warden.tools.base import ToolBackend
from warden.tools.github import BRANCH_PREFIX, UpgradeBackend, UpgradeTarget
from warden.tools.sandbox import RepoSpec, SandboxBackend
from warden.upgrade.trigger import parse_renovate_pr

log = logging.getLogger(__name__)


class UpgradeTrigger(BaseModel):
    """What the webhook knows: enough to find the PR."""

    repo: str
    installation_id: int
    pr_number: int
    head_sha: str
    head_ref: str


# --- collaborators (real by default, replaced in tests) ---------------------------------------

_lock = threading.Lock()
_github: GitHubApp | None = None
_sandbox: SandboxProvider | None = None
_backends: dict[str, UpgradeBackend] = {}


def github_app() -> GitHubApp:
    global _github
    with _lock:
        if _github is None:
            _github = GitHubApp.from_settings(get_settings())
        return _github


def sandbox_provider() -> SandboxProvider:
    global _sandbox
    with _lock:
        if _sandbox is None:
            s = get_settings()
            if not s.e2b_api_key:
                raise RuntimeError("E2B_API_KEY is not set")
            _sandbox = E2BProvider(s.e2b_api_key, s.sandbox_template)
        return _sandbox


def set_collaborators(github: GitHubApp | None, sandbox: SandboxProvider | None) -> None:
    """Tests: swap in a fake GitHub and a fake sandbox (None restores the real ones lazily)."""
    global _github, _sandbox
    with _lock:
        _github, _sandbox = github, sandbox
        _backends.clear()


def upgrade_backend(job_id: str) -> ToolBackend:
    """Backend factory (tools.base.set_backend_factory): one cached backend per running job."""
    with _lock:
        cached = _backends.get(job_id)
    if cached is not None:
        return cached
    row = upgrade_db.get_upgrade_job(job_id)
    if row is None:
        raise RuntimeError(f"no tool backend for job {job_id}: not an upgrade job")
    target = UpgradeTarget(row.repo, row.pr_number, row.head_sha, row.base_branch)
    workspace = SandboxBackend(
        job_id,
        RepoSpec(f"https://github.com/{row.repo}.git", row.head_sha, row.base_branch),
        sandbox_provider(),
    )
    backend = UpgradeBackend(
        job_id,
        workspace,
        github_app().repo(row.repo, row.installation_id),
        target,
        on_close=_forget,
    )
    with _lock:
        return _backends.setdefault(job_id, backend)


def _forget(job_id: str) -> None:
    with _lock:
        _backends.pop(job_id, None)


# --- workflow -----------------------------------------------------------------------------------


def build_task(row: UpgradeJob, slug: str) -> AgentTask:
    """The agent's brief. Checkpoint 3.4 sharpens it; 3.3 needs a working end-to-end task."""
    goal = (
        f"Renovate PR #{row.pr_number} in {row.repo} ({row.title}) upgrades: {row.packages}. "
        "CI fails on it. Find what the new major version broke, fix the code so the existing "
        f"tests pass, push the fix to branch {BRANCH_PREFIX}{slug}, call wait_for_ci, and when CI "
        f"passes open a pull request into {row.base_branch} and comment on PR #{row.pr_number} "
        "with a link to it."
    )
    return AgentTask(goal=goal, purpose="demo", bump="major")


@DBOS.step()
def triage_step(trigger_json: dict[str, Any]) -> dict[str, Any]:
    """Confirm it is a Renovate major bump at the same head commit; save the job's target."""
    t = UpgradeTrigger.model_validate(trigger_json)
    pr = github_app().repo(t.repo, t.installation_id).get_pull(t.pr_number)
    head_sha = str(pr["head"]["sha"])
    if head_sha != t.head_sha:
        return {"skip": f"PR moved on to {head_sha[:12]}; that commit gets its own check suite"}
    if pr.get("state") != "open":
        return {"skip": "PR is not open"}
    bump = parse_renovate_pr(pr)
    if bump is None:
        return {"skip": "not a Renovate PR"}
    if not bump.major:
        return {"skip": f"not a major bump ({bump.summary})"}
    row = UpgradeJob(
        job_id=DBOS.workflow_id or "",
        repo=t.repo,
        installation_id=t.installation_id,
        pr_number=t.pr_number,
        head_sha=head_sha,
        head_ref=str(pr["head"]["ref"]),
        base_branch=str(pr["base"]["repo"]["default_branch"]),
        title=str(pr.get("title", "")),
        bump="major",
        packages=bump.summary,
    )
    upgrade_db.save_upgrade_job(row)
    return {"task": build_task(row, bump.slug).model_dump(mode="json")}


@DBOS.step()
def skip_job_step(reason: str) -> None:
    job_id = DBOS.workflow_id or ""
    record_job_started(job_id, "upgrade")
    record_job_finished(job_id, "skipped", reason)


@DBOS.workflow()
def upgrade_workflow(trigger_json: dict[str, Any]) -> dict[str, Any]:
    with bind_job_id(DBOS.workflow_id or ""):
        triage = triage_step(trigger_json)
        if "skip" in triage:
            log.info("upgrade skipped", extra={"reason": triage["skip"]})
            skip_job_step(str(triage["skip"]))
            return {"status": "skipped", "reason": triage["skip"]}
    return run_agent_job(triage["task"], kind="upgrade")
