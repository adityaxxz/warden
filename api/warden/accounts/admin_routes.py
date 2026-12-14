"""Admin area routes (Checkpoint 3.9, the Users slice of 4.3). A signed-in admin or the bearer
key; 404 for everyone else (`current_admin`).

- `GET /admin/accounts`: every account with role, status, last seen, sessions and activity
- `PATCH /admin/accounts/{id}`: allow, waitlist or block (admins always stay allowed)
- `POST /admin/accounts/{id}/sign-out`: end all of the account's sessions
- `GET|POST /admin/kill-switch`: read or flip the switch for new user jobs (D-32)
- `GET /admin/overview` (4.3): today's LLM quota per provider and pool, sandbox credit, eval
  batch progress with days left at the eval pool's daily cap, and the latest jobs of every account
"""

import logging
from typing import Any, Literal

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel

from warden.accounts import capacity, jobs, store
from warden.accounts.tenant import ADMIN
from warden.auth import sessions
from warden.auth.guards import CurrentAdmin
from warden.config import get_settings
from warden.db.sandbox import sandbox_usage
from warden.evals import store as eval_store
from warden.evals.routes import EPISODE_REQUESTS_GUESS
from warden.llm.runtime import get_router

log = logging.getLogger(__name__)
router = APIRouter(prefix="/admin", tags=["admin"])


class StatusPatch(BaseModel):
    beta_status: Literal["allowed", "waitlist", "blocked"]


class KillSwitch(BaseModel):
    paused: bool


@router.get("/accounts")
def accounts(admin: CurrentAdmin) -> dict[str, Any]:
    start, _ = capacity.day_bounds(capacity.now(), get_settings())
    rows = store.admin_accounts(start)
    return {
        "accounts": [r.as_dict() for r in rows],
        "signups_open": get_settings().signups_open,
        "paused": capacity.is_paused(),
    }


@router.patch("/accounts/{account_id}")
def set_status(account_id: int, patch: StatusPatch, admin: CurrentAdmin) -> dict[str, Any]:
    target = store.get_account(account_id)
    if target is None:
        raise HTTPException(404, "no such account")
    if target.role == "admin":
        raise HTTPException(422, "admins are always allowed (ADMIN_GITHUB_IDS)")
    row = store.set_status_by_id(account_id, patch.beta_status)
    if row is None:
        raise HTTPException(404, "no such account")
    log.info("account status", extra={"account": row.login, "status": row.beta_status, "by": admin})
    return {"id": row.id, "login": row.login, "beta_status": row.beta_status}


@router.post("/accounts/{account_id}/sign-out")
def sign_out(account_id: int, admin: CurrentAdmin) -> dict[str, Any]:
    target = store.get_account(account_id)
    if target is None:
        raise HTTPException(404, "no such account")
    ended = sessions.end_all(account_id)
    log.info("signed out everywhere", extra={"account": target.login, "by": admin})
    return {"id": account_id, "ended": ended}


@router.get("/kill-switch")
def kill_switch_state(admin: CurrentAdmin) -> dict[str, bool]:
    return {"paused": capacity.is_paused()}


@router.post("/kill-switch")
def kill_switch(req: KillSwitch, admin: CurrentAdmin) -> dict[str, bool]:
    """D-32: stop (or allow again) new user jobs; running ones finish. Admin jobs are not held."""
    capacity.set_paused(req.paused, admin)
    log.info("kill switch", extra={"paused": req.paused, "by": admin})
    return {"paused": capacity.is_paused()}


@router.get("/overview")
def overview(admin: CurrentAdmin) -> dict[str, Any]:
    settings = get_settings()
    usage = sandbox_usage(settings)
    per_day = max(1, settings.gemini_daily_requests_eval_dev)
    evals: list[dict[str, Any]] = []
    for b in eval_store.progress():
        left = b["queued"] + b["running"]
        need = left * (b["requests_per_episode"] or EPISODE_REQUESTS_GUESS)
        evals.append({**b, "requests_left": round(need), "days_left": round(need / per_day, 1)})
    return {
        "quota": get_router().ledger.report(),
        "eval_pool_per_day": settings.gemini_daily_requests_eval_dev,
        "plain_arm": settings.upgrade_plain_arm,  # D-46: warn while new admin jobs run plain
        "sandbox": {
            "sessions": usage.sessions,
            "seconds": usage.seconds,
            "cost_usd": round(usage.cost_usd, 4),
            "credit_usd": settings.e2b_credit_usd,
            "credit_remaining_usd": round(settings.e2b_credit_usd - usage.cost_usd, 4),
        },
        "evals": evals,
        "jobs": [j.model_dump(mode="json") for j in jobs.list_jobs(ADMIN, limit=15)],
    }
