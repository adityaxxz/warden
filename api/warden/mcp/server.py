"""Warden's MCP server (Checkpoint 4.4, D-12): plain tools over Streamable HTTP at `/mcp`.

Every call is authenticated by a per-account token (`Authorization: Bearer wdn_...`, created in
Settings) and sees exactly what the dashboard shows that account: the same tenant data layer, and
the same live GitHub write-access check before an approval is decided. A middleware answers 401
early; each tool authenticates its own call from the request headers too, so no identity is ever
carried across tasks.

Blocking work (database, GitHub, sync DBOS APIs) runs in worker threads: tools are async.
"""

import asyncio
import logging
from collections.abc import Awaitable, Callable, MutableMapping
from typing import Any, Literal

from dbos import DBOS, SetWorkflowID
from fastapi import HTTPException
from mcp.server import MCPServer
from mcp.server.mcpserver import Context
from mcp.server.mcpserver.exceptions import ToolError
from mcp.server.transport_security import TransportSecuritySettings

from warden.accounts import jobs, store
from warden.accounts.job_routes import DecisionRequest, _decide  # pyright: ignore[reportPrivateUsage]
from warden.accounts.tenant import Viewer
from warden.config import get_settings
from warden.mcp import tokens
from warden.upgrade.trigger import BOT_BRANCHES, CI_APP, FAILING, as_dict, upgrade_job_id

log = logging.getLogger(__name__)

Scope = MutableMapping[str, Any]
Message = MutableMapping[str, Any]
Receive = Callable[[], Awaitable[Message]]
Send = Callable[[Message], Awaitable[None]]
ASGIApp = Callable[[Scope, Receive, Send], Awaitable[None]]

AUDIT_SHOWN = 12

mcp = MCPServer(
    name="warden",
    title="Warden",
    instructions=(
        "Warden fixes the breaking changes in Renovate and Dependabot major-version upgrade PRs on "
        "the user's "
        "public npm/TypeScript repos, under policy. Use these tools to see the user's jobs, "
        "check a job's progress, and approve or reject what Warden asks before opening a pull "
        "request. "
        "Always show the user what an approval would do (its summary) and ask before resolving it."
    ),
)


class ToolFailure(ToolError):
    """A tool's refusal, shown to the client as the error text (the SDK hides other errors)."""


def _bearer(headers: object) -> str | None:
    get = getattr(headers, "get", None)
    raw = str(get("authorization") or "") if callable(get) else ""
    return raw.removeprefix("Bearer ").strip() or None


async def _viewer(ctx: Context) -> Viewer:
    account = await asyncio.to_thread(tokens.account_for, _bearer(ctx.headers))
    if account is None:
        raise ToolFailure("not authorised: create a token in Warden's Settings")
    return Viewer(account.id, account.login)


def _job_url(job_id: str) -> str:
    return f"{get_settings().dashboard_origin.rstrip('/')}/jobs/{job_id}"


@mcp.tool()
async def list_jobs(
    ctx: Context, status: str | None = None, limit: int = 10
) -> list[dict[str, Any]]:
    """The user's upgrade jobs, newest first. `status` filters (running, waiting_approval,
    succeeded, failed, queued); `limit` is at most 50."""
    viewer = await _viewer(ctx)
    rows = await asyncio.to_thread(
        jobs.list_jobs, viewer, status=status, limit=min(max(limit, 1), 50)
    )
    return [
        {
            **r.model_dump(
                mode="json",
                include={"job_id", "status", "repo", "pr_number", "packages", "created_at"},
            ),
            "url": _job_url(r.job_id),
        }
        for r in rows
    ]


def job_totals(totals: jobs.JobTotals) -> dict[str, Any]:
    """A job's totals as MCP shows them: never the model, as users never see which model or
    provider ran their job (the dashboard doesn't show it either)."""
    return totals.model_dump(mode="json", exclude={"last_test_result", "model"})


@mcp.tool()
async def get_job_status(ctx: Context, job_id: str) -> dict[str, Any]:
    """One job: status, the upgrade, totals, whether it waits for an approval, the fix PR, and its
    latest timeline entries (tool calls with the policy decision for each)."""
    viewer = await _viewer(ctx)
    job = await asyncio.to_thread(jobs.get_job, viewer, job_id)
    if job is None:
        raise ToolFailure(f"no job {job_id} that you can see")
    pending = [a for a in job.approvals if a.status == "pending"]
    return {
        "job_id": job.job_id,
        "status": job.status,
        "repo": job.repo,
        "upgrade": job.packages,
        "renovate_pr": job.renovate_pr_url,
        "fix_pr": job.delivered_pr_url,
        "error": job.error,
        "waiting_for_approval": pending[0].summary if pending else None,
        "totals": job_totals(job.totals),
        "latest_steps": [
            {
                "step": a.step,
                "action": a.action,
                "decision": a.decision,
                "rule": a.rule_id,
                "result": (a.result or "")[:200],
            }
            for a in job.audit[-AUDIT_SHOWN:]
        ],
        "url": _job_url(job.job_id),
    }


@mcp.tool()
async def list_pending_approvals(ctx: Context) -> list[dict[str, Any]]:
    """What Warden is waiting for the user to decide, with what each approval would do."""
    viewer = await _viewer(ctx)
    rows = await asyncio.to_thread(jobs.pending_approvals, viewer)
    return [
        {
            "job_id": a.job_id,
            "repo": a.repo,
            "pr_number": a.pr_number,
            "action": a.tool,
            "summary": a.summary,
            "rule": a.rule_id,
            "reason": a.reason,
            "expires_at": a.expires_at.isoformat() if a.expires_at else None,
            "url": _job_url(a.job_id),
        }
        for a in rows
    ]


@mcp.tool()
async def resolve_approval(
    ctx: Context, job_id: str, decision: Literal["approve", "reject"], note: str | None = None
) -> dict[str, Any]:
    """Approve or reject the job's pending approval (needs write access to the repository on
    GitHub, checked live). Approving lets Warden do what the approval's summary says."""
    viewer = await _viewer(ctx)
    verdict: Literal["approved", "rejected"] = "approved" if decision == "approve" else "rejected"
    try:
        row = await asyncio.to_thread(
            _decide, job_id, verdict, DecisionRequest(note=note[:2000] if note else None), viewer
        )
    except HTTPException as e:
        raise ToolFailure(str(e.detail)) from None
    log.info(
        "approval decided over MCP", extra={"job_id": job_id, "status": verdict, "by": viewer.login}
    )
    return {
        "job_id": job_id,
        "status": row.status,
        "decided_by": row.decided_by,
        "url": _job_url(job_id),
    }


def _start(viewer: Viewer, repo: str, pr_number: int) -> dict[str, Any]:
    # Imported here: the upgrade workflow pulls in the whole agent stack.
    from warden.upgrade.workflow import UpgradeTrigger, github_app, upgrade_workflow

    if viewer.account_id is None:
        raise ToolFailure("an account token is needed")
    mine = {r.full_name.lower(): r for r in store.account_repos(viewer.account_id)}
    found = mine.get(repo.lower())
    if found is None or not found.enabled:
        raise ToolFailure(f"{repo} is not one of your enabled repositories in Warden")
    gh = github_app().repo(found.full_name, found.installation_id)
    pr = gh.get_pull(pr_number)
    head = as_dict(pr.get("head"))
    ref, sha = str(head.get("ref", "")), str(head.get("sha", ""))
    if pr.get("state") != "open" or not ref.startswith(BOT_BRANCHES):
        raise ToolFailure(f"#{pr_number} is not an open Renovate or Dependabot (npm) pull request")
    suites = [s for s in gh.check_suites(sha) if as_dict(s.get("app")).get("slug") == CI_APP]
    if not any(s.get("conclusion") in FAILING for s in suites):
        state = (
            ", ".join(str(s.get("conclusion") or s.get("status")) for s in suites) or "no CI run"
        )
        raise ToolFailure(
            f"CI has not failed on #{pr_number}'s latest commit ({state}): nothing to fix yet"
        )
    job_id = upgrade_job_id(found.full_name, pr_number, sha)
    with SetWorkflowID(job_id):  # the same ID twice is a no-op: one job per PR head commit
        DBOS.start_workflow(
            upgrade_workflow,
            UpgradeTrigger(
                repo=found.full_name,
                installation_id=found.installation_id,
                pr_number=pr_number,
                head_sha=sha,
                head_ref=ref,
            ).model_dump(),
        )
    return {
        "job_id": job_id,
        "url": _job_url(job_id),
        "note": "started (or already running for this commit)",
    }


@mcp.tool()
async def start_upgrade_job(ctx: Context, repo: str, pr_number: int) -> dict[str, Any]:
    """Start Warden on a Renovate or Dependabot major-version PR whose CI failed, in one of the
    user's enabled repos (normally this happens by itself when CI fails). The usual daily limits
    apply."""
    viewer = await _viewer(ctx)
    return await asyncio.to_thread(_start, viewer, repo, pr_number)


def mcp_app() -> ASGIApp:
    """The MCP endpoint as an ASGI app for `app.mount("/mcp", ...)`, behind the token check.
    Stateless JSON responses: no sessions to keep across restarts or deploys."""
    inner = mcp.streamable_http_app(
        streamable_http_path="/",
        stateless_http=True,
        json_response=True,
        # DNS-rebinding protection guards servers that trust cookies or localhost; every request
        # here must carry a secret bearer token, which a rebinding page cannot add.
        transport_security=TransportSecuritySettings(enable_dns_rebinding_protection=False),
    )

    async def guarded(scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] == "http":
            headers = {k.decode().lower(): v.decode() for k, v in scope.get("headers", [])}
            token = headers.get("authorization", "").removeprefix("Bearer ").strip() or None
            if await asyncio.to_thread(tokens.account_for, token) is None:
                body = b'{"error":"invalid or missing Warden token (create one in Settings)"}'
                await send(
                    {
                        "type": "http.response.start",
                        "status": 401,
                        "headers": [
                            (b"content-type", b"application/json"),
                            (b"www-authenticate", b'Bearer realm="warden"'),
                        ],
                    }
                )
                await send({"type": "http.response.body", "body": body})
                return
        await inner(scope, receive, send)

    return guarded
