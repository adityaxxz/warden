"""FastAPI app with DBOS launched in-process."""

import asyncio
import json
import logging
import uuid
from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from typing import Any, Literal

from dbos import DBOS, DBOSConfig, SetWorkflowID
from fastapi import FastAPI, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel, Field

from warden.accounts.routes import router as repo_routes
from warden.agent import loop as _agent_loop  # noqa: F401  # pyright: ignore[reportUnusedImport]  (registers agent workflows)
from warden.agent.loop import approval_topic
from warden.api_auth import REQUIRE_KEY, api_docs_config, check_api_key_config
from warden.auth.routes import router as auth_routes
from warden.config import get_settings
from warden.db import approvals as approvals_db
from warden.db.jobs import get_job
from warden.db.models import Approval
from warden.db.sandbox import sandbox_usage
from warden.llm import queue as llm_queue  # registers LLM workflows and queues
from warden.llm.runtime import get_router
from warden.observability.logging import bind_job_id, configure_logging
from warden.tools.base import set_backend_factory
from warden.upgrade.workflow import upgrade_backend
from warden.webhooks.catchup import apply_catchup_schedule
from warden.webhooks.github import router as github_webhooks
from warden.workflows.hello import hello_workflow

log = logging.getLogger(__name__)


@asynccontextmanager
async def lifespan(_app: FastAPI) -> AsyncGenerator[None]:
    settings = get_settings()
    configure_logging(settings.log_level)
    check_api_key_config(settings)  # prod refuses to start without a strong API key
    if not settings.warden_api_key:
        log.warning("WARDEN_API_KEY is not set: the API is open (allowed outside prod only)")
    config: DBOSConfig = {
        "name": "warden",
        "system_database_url": settings.dbos_database_url,
        "log_level": settings.log_level,
        "application_version": settings.workflow_version,
    }
    # Before launch: recovery may resume upgrade jobs at once, and they need their backends.
    set_backend_factory(upgrade_backend)
    DBOS(config=config)
    DBOS.launch()  # also recovers workflows left unfinished by a crash
    # register_queue refuses to run on the event loop; do it in a worker thread.
    await asyncio.to_thread(llm_queue.register_llm_queues, settings)
    # D-24: redeliver webhooks GitHub could not deliver (production only; sync DBOS API).
    await asyncio.to_thread(apply_catchup_schedule, settings)
    log.info(
        "warden started",
        extra={"env": settings.warden_env, "llm_queues": list(llm_queue.QUEUE_NAMES.values())},
    )
    yield
    DBOS.destroy()


app = FastAPI(title="Warden", lifespan=lifespan, **api_docs_config(get_settings()))
# Signed by GitHub (HMAC) instead of the bearer key: the D-20 exception.
app.include_router(github_webhooks)
# Signed-in users (D-11): the session cookie instead of the bearer key (D-20 amendment). The
# bearer key stays for admin scripts and machine clients.
app.include_router(auth_routes)
app.include_router(repo_routes)
# The dashboard calls the API from its own origin with the cookie (D-35); nothing else may.
app.add_middleware(
    CORSMiddleware,
    allow_origins=[get_settings().dashboard_origin.rstrip("/")],
    allow_credentials=True,
    allow_methods=["GET", "POST", "PATCH", "DELETE"],
    allow_headers=["Content-Type"],
)


class CreateJobRequest(BaseModel):
    kind: Literal["hello"] = "hello"


class CreateJobResponse(BaseModel):
    job_id: str
    status: str


class StepView(BaseModel):
    step_id: int
    name: str
    started_at: datetime | None
    completed_at: datetime | None
    error: str | None


class JobView(BaseModel):
    job_id: str
    kind: str | None
    status: str
    created_at: datetime | None
    updated_at: datetime | None
    finished_at: datetime | None
    error: str | None
    steps: list[StepView]


def _ms(epoch_ms: int | None) -> datetime | None:
    return datetime.fromtimestamp(epoch_ms / 1000, UTC) if epoch_ms is not None else None


@app.get("/health")
def health() -> dict[str, str]:
    """Liveness plus the deployed commit, so a deploy can confirm the new build is serving."""
    return {"status": "ok", "version": get_settings().git_sha}


@app.get("/budget", dependencies=REQUIRE_KEY)
def budget() -> dict[str, Any]:
    """Today's free-tier usage per LLM provider and pool, plus all-time sandbox credit (D-07)."""
    settings = get_settings()
    usage = sandbox_usage(settings)
    return {
        "providers": get_router().ledger.report(),
        "sandbox": {
            "sessions": usage.sessions,
            "seconds": usage.seconds,
            "cost_usd": usage.cost_usd,
            "credit_remaining_usd": round(settings.e2b_credit_usd - usage.cost_usd, 4),
        },
    }


@app.post("/jobs", status_code=202, dependencies=REQUIRE_KEY)
def create_job(req: CreateJobRequest) -> CreateJobResponse:
    job_id = str(uuid.uuid4())
    with bind_job_id(job_id), SetWorkflowID(job_id):
        DBOS.start_workflow(hello_workflow)
        log.info("job started", extra={"kind": req.kind})
    return CreateJobResponse(job_id=job_id, status="running")


@app.get("/jobs/{job_id}", dependencies=REQUIRE_KEY)
def read_job(job_id: str) -> JobView:
    wf = DBOS.get_workflow_status(job_id)
    if wf is None:
        raise HTTPException(status_code=404, detail="job not found")
    job = get_job(job_id)
    steps = [
        StepView(
            step_id=s["function_id"],
            name=s["function_name"].rsplit(".", 1)[-1],
            started_at=_ms(s["started_at_epoch_ms"]),
            completed_at=_ms(s["completed_at_epoch_ms"]),
            error=repr(s["error"]) if s["error"] is not None else None,
        )
        for s in DBOS.list_workflow_steps(job_id, load_output=False)
    ]
    return JobView(
        job_id=job_id,
        kind=job.kind if job else None,
        # Until the first step writes the job row, report the workflow as pending.
        status=job.status if job else "pending",
        created_at=job.created_at if job else None,
        updated_at=job.updated_at if job else None,
        finished_at=job.finished_at if job else None,
        error=job.error if job else None,
        steps=steps,
    )


# --- approvals (D-25; the 3.5 inbox builds on these) --------------------------------------------


class ApprovalView(BaseModel):
    call_key: str
    job_id: str
    tool: str
    rule_id: str
    reason: str
    request: dict[str, Any]
    status: str
    decided_by: str | None
    note: str | None
    created_at: datetime | None
    decided_at: datetime | None


class DecisionRequest(BaseModel):
    by: str = Field(default="owner", min_length=1, max_length=100)
    note: str | None = Field(default=None, max_length=2_000)


def _approval_view(row: Approval) -> ApprovalView:
    return ApprovalView(
        call_key=row.call_key,
        job_id=row.job_id,
        tool=row.tool,
        rule_id=row.rule_id,
        reason=row.reason,
        request=json.loads(row.request),
        status=row.status,
        decided_by=row.decided_by,
        note=row.note,
        created_at=row.created_at,
        decided_at=row.decided_at,
    )


@app.get("/approvals", dependencies=REQUIRE_KEY)
def list_pending_approvals() -> list[ApprovalView]:
    return [_approval_view(r) for r in approvals_db.pending()]


@app.get("/jobs/{job_id}/approvals", dependencies=REQUIRE_KEY)
def job_approvals(job_id: str) -> list[ApprovalView]:
    return [_approval_view(r) for r in approvals_db.for_job(job_id)]


def _decide(job_id: str, verdict: approvals_db.Verdict, req: DecisionRequest) -> ApprovalView:
    row = approvals_db.decide(job_id, verdict, by=req.by, note=req.note)
    if row is None:
        raise HTTPException(404, "this job has no pending approval")
    # The row is the decision; the message wakes the job (deduplicated per approval).
    DBOS.send(
        job_id,
        {"status": verdict},
        approval_topic(row.call_key),
        idempotency_key=f"approval:{row.call_key}",
    )
    log.info("approval decided", extra={"job_id": job_id, "status": verdict, "by": req.by})
    return _approval_view(row)


@app.post("/jobs/{job_id}/approve", dependencies=REQUIRE_KEY)
def approve(job_id: str, req: DecisionRequest | None = None) -> ApprovalView:
    return _decide(job_id, "approved", req or DecisionRequest())


@app.post("/jobs/{job_id}/reject", dependencies=REQUIRE_KEY)
def reject(job_id: str, req: DecisionRequest | None = None) -> ApprovalView:
    return _decide(job_id, "rejected", req or DecisionRequest())
