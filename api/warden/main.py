"""FastAPI app with DBOS launched in-process."""

import asyncio
import logging
import uuid
from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager
from typing import Any, Literal

from dbos import DBOS, DBOSConfig, SetWorkflowID
from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel, Field

from warden.accounts import capacity
from warden.accounts.job_routes import router as job_routes
from warden.accounts.routes import router as repo_routes
from warden.agent import loop as _agent_loop  # noqa: F401  # pyright: ignore[reportUnusedImport]  (registers agent workflows)
from warden.api_auth import REQUIRE_KEY, api_docs_config, check_api_key_config
from warden.auth.routes import router as auth_routes
from warden.config import get_settings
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
# Jobs and approvals (3.6): the session cookie or the bearer key (admin scripts).
app.include_router(job_routes)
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


class KillSwitch(BaseModel):
    paused: bool
    by: str = Field(default="admin", min_length=1, max_length=100)


@app.post("/admin/kill-switch", dependencies=REQUIRE_KEY)
def kill_switch(req: KillSwitch) -> dict[str, bool]:
    """D-32: stop (or allow again) new user jobs; running ones finish. Admin jobs are not held."""
    capacity.set_paused(req.paused, req.by)
    log.info("kill switch", extra={"paused": req.paused, "by": req.by})
    return {"paused": capacity.is_paused()}


@app.post("/jobs", status_code=202, dependencies=REQUIRE_KEY)
def create_job(req: CreateJobRequest) -> CreateJobResponse:
    job_id = str(uuid.uuid4())
    with bind_job_id(job_id), SetWorkflowID(job_id):
        DBOS.start_workflow(hello_workflow)
        log.info("job started", extra={"kind": req.kind})
    return CreateJobResponse(job_id=job_id, status="running")
