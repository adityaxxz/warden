"""GitHub App webhooks (3.3). Exempt from the bearer key (D-20 amendment): GitHub signs every
delivery with HMAC-SHA256 over the raw body (`X-Hub-Signature-256`), and that signature is
required instead. Without a configured secret every request is refused.

Routing (`route_event`) is separate from DBOS (`DbosActions`) so it is unit-testable:
- check_suite completed on a commit Warden pushed -> deliver the CI result to the waiting job
- check_suite completed, failing, GitHub Actions, on a PR from a renovate/ or (D-54)
  dependabot/npm_and_yarn/ branch -> start (or
  re-find) the upgrade job for that PR commit
- installation / installation_repositories -> keep installations and repos in sync (3.5); an
  uninstall starts a durable cleanup
- anything else, or a repo that is not enabled -> acknowledged and ignored

A repo is enabled when its `repos` row says so (signed-in users, 3.5) or it is on the
REPO_ALLOWLIST development override (empty in production).
"""

import asyncio
import hashlib
import hmac
import json
import logging
from typing import Any, Protocol

from dbos import DBOS, SetWorkflowID
from fastapi import APIRouter, HTTPException, Request

from warden.accounts import capacity
from warden.accounts import store as accounts
from warden.accounts.sync import (
    INSTALL_EVENTS,
    apply_event,
    cleanup_workflow_id,
    installation_cleanup_workflow,
)
from warden.config import Settings, get_settings
from warden.db import upgrade as upgrade_db
from warden.upgrade.trigger import (
    BOT_BRANCHES,
    CI_APP,
    FAILING,
    as_dict,
    as_list,
    ci_topic,
    upgrade_job_id,
)
from warden.upgrade.workflow import UpgradeTrigger, upgrade_workflow

log = logging.getLogger(__name__)
router = APIRouter()


def verify_signature(secret: str, body: bytes, header: str | None) -> bool:
    if not header or not header.startswith("sha256="):
        return False
    expected = hmac.new(secret.encode(), body, hashlib.sha256).hexdigest()
    return hmac.compare_digest(expected, header.removeprefix("sha256="))


class WebhookActions(Protocol):
    def job_for_commit(self, sha: str) -> str | None: ...

    def resolve_ci(
        self, job_id: str, sha: str, message: dict[str, Any], dedupe_key: str
    ) -> None: ...

    def start_upgrade(self, job_id: str, trigger: UpgradeTrigger) -> None: ...

    def repo_enabled(self, full_name: str) -> bool: ...

    def installation_changed(
        self, event: str, payload: dict[str, Any], enable: frozenset[str]
    ) -> dict[str, Any]: ...


class DbosActions:
    def job_for_commit(self, sha: str) -> str | None:
        return upgrade_db.job_for_commit(sha)

    def resolve_ci(self, job_id: str, sha: str, message: dict[str, Any], dedupe_key: str) -> None:
        DBOS.send(job_id, message, ci_topic(sha), idempotency_key=dedupe_key)

    def start_upgrade(self, job_id: str, trigger: UpgradeTrigger) -> None:
        # Same ID twice is a no-op in DBOS: one job per PR head commit.
        with SetWorkflowID(job_id):
            DBOS.start_workflow(upgrade_workflow, trigger.model_dump())

    def repo_enabled(self, full_name: str) -> bool:
        repo = accounts.enabled_repo(full_name)
        # D-32: only repos whose owner is allowed (not waitlisted or blocked).
        return repo is not None and capacity.repo_may_run(repo.id, repo.installation_id)

    def installation_changed(
        self, event: str, payload: dict[str, Any], enable: frozenset[str]
    ) -> dict[str, Any]:
        def cleanup(installation_id: int) -> None:
            with SetWorkflowID(cleanup_workflow_id(installation_id)):  # once per installation
                DBOS.start_workflow(installation_cleanup_workflow, installation_id)

        return apply_event(event, payload, enable, cleanup)


def route_event(
    event: str, payload: dict[str, Any], settings: Settings, actions: WebhookActions
) -> dict[str, Any]:
    if event == "ping":
        return {"result": "pong"}
    if event in INSTALL_EVENTS:
        return actions.installation_changed(event, payload, settings.allowed_repos)
    repo = str(as_dict(payload.get("repository")).get("full_name", ""))
    if not repo:
        return {"result": "ignored", "why": f"{event} without a repository"}
    if repo.lower() not in settings.allowed_repos and not actions.repo_enabled(repo):
        return {"result": "ignored", "why": f"{repo} is not enabled"}
    if event != "check_suite" or payload.get("action") != "completed":
        return {"result": "ignored", "why": f"{event}.{payload.get('action')} not handled yet"}

    suite = as_dict(payload.get("check_suite"))
    sha = str(suite["head_sha"])
    conclusion = suite.get("conclusion")
    app = str(as_dict(suite.get("app")).get("slug", ""))

    job_id = actions.job_for_commit(sha)
    if job_id is not None:
        if app != CI_APP:
            return {"result": "ignored", "why": f"check suite from {app}, waiting for {CI_APP}"}
        message = {"sha": sha, "conclusion": conclusion, "repo": repo, "app": app}
        actions.resolve_ci(job_id, sha, message, dedupe_key=f"ci:{suite['id']}")
        return {"result": "ci_delivered", "job_id": job_id, "conclusion": conclusion}

    if app != CI_APP or conclusion not in FAILING:
        return {"result": "ignored", "why": f"{app} check suite {conclusion}"}
    installation = int(as_dict(payload.get("installation")).get("id", 0))
    started: list[str] = []
    for pr in map(as_dict, as_list(suite.get("pull_requests"))):
        head = as_dict(pr.get("head"))
        if not str(head.get("ref", "")).startswith(BOT_BRANCHES) or head.get("sha") != sha:
            continue
        number = int(pr["number"])
        job = upgrade_job_id(repo, number, sha)
        actions.start_upgrade(
            job,
            UpgradeTrigger(
                repo=repo,
                installation_id=installation,
                pr_number=number,
                head_sha=sha,
                head_ref=str(head["ref"]),
            ),
        )
        started.append(job)
    if not started:
        return {"result": "ignored", "why": "failing suite, but not on a Renovate or Dependabot PR"}
    return {"result": "upgrade_started", "job_ids": started}


@router.post("/webhooks/github", status_code=202)
async def github_webhook(request: Request) -> dict[str, Any]:
    settings = get_settings()
    if not settings.github_webhook_secret:
        raise HTTPException(503, "webhook secret not configured")
    body = await request.body()
    if not verify_signature(
        settings.github_webhook_secret, body, request.headers.get("x-hub-signature-256")
    ):
        raise HTTPException(401, "invalid signature")
    event = request.headers.get("x-github-event", "")
    try:
        payload: dict[str, Any] = json.loads(body)
    except ValueError:
        raise HTTPException(400, "body is not JSON") from None
    # Sync DBOS calls must not run on the event loop.
    result = await asyncio.to_thread(route_event, event, payload, settings, DbosActions())
    log.info(
        "github webhook",
        extra={"event": event, "delivery": request.headers.get("x-github-delivery"), **result},
    )
    return result
