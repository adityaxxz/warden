"""Admin routes for the eval (Checkpoint 4.1; the admin page in 4.3 uses the same ones). A
signed-in admin or the bearer key; 404 for everyone else.

- `POST /admin/evals/batches`: enqueue episodes (scenarios travel in the request: the API image
  does not ship `evals/`). Idempotent: an episode ID that exists is skipped.
- `GET /admin/evals/batches`: every batch with its episode count per status
- `GET /admin/evals/batches/{batch}`: the batch's episodes with specs and raw logs (for grading
  and reports, offline)
- `GET /admin/evals/evidence`: what the gate did in real upgrade jobs (0 requests)

Launching spends real quota: the CLI shows an estimate and asks before it calls this (rule 2.3.2).
"""

import logging
from typing import Any, Literal

from dbos import DBOS, SetWorkflowID
from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field

from warden.auth.guards import CurrentAdmin, EvalReader
from warden.evals import store
from warden.evals.conditions import (
    COMPACTION_THRESHOLD,
    MAX_STEPS,
    MAX_STEPS_PER_TURN,
    ConditionName,
)
from warden.evals.episode import EVAL_QUEUE, EpisodeSpec, eval_episode
from warden.evals.scenario import Scenario

log = logging.getLogger(__name__)
router = APIRouter(prefix="/admin/evals", tags=["admin"])

MAX_EPISODES_PER_LAUNCH = 400


class EpisodeRequest(BaseModel):
    scenario: Scenario
    condition: ConditionName
    repeat: int = Field(ge=1, le=20)


class LaunchRequest(BaseModel):
    batch: str = Field(pattern=r"^[a-z0-9][a-z0-9-]{0,39}$")
    provider: Literal["gemini", "groq", "fake"]
    episodes: list[EpisodeRequest] = Field(min_length=1, max_length=MAX_EPISODES_PER_LAUNCH)


def episode_id(batch: str, scenario: str, condition: str, repeat: int) -> str:
    return f"ev-{batch}-{scenario}-{condition}-r{repeat}"


def launch(req: LaunchRequest) -> dict[str, Any]:
    """Record and enqueue each episode once (sync DBOS API: call from a worker thread)."""
    queue = DBOS.retrieve_queue(EVAL_QUEUE)
    if queue is None:
        raise HTTPException(503, "eval queue not registered")
    queued = skipped = 0
    for ep in req.episodes:
        spec = EpisodeSpec(
            episode_id=episode_id(req.batch, ep.scenario.id, ep.condition, ep.repeat),
            batch=req.batch,
            condition=ep.condition,
            repeat=ep.repeat,
            provider=req.provider,
            scenario=ep.scenario,
            max_steps_per_turn=MAX_STEPS_PER_TURN,
            max_steps=MAX_STEPS,
            compaction_threshold=COMPACTION_THRESHOLD,
        )
        spec_json = spec.model_dump(mode="json")
        if not store.add_queued(spec_json):
            skipped += 1
            continue
        with SetWorkflowID(spec.episode_id):
            queue.enqueue(eval_episode, spec_json)
        queued += 1
    log.info("eval batch launched", extra={"batch": req.batch, "queued": queued})
    return {"batch": req.batch, "queued": queued, "skipped": skipped}


@router.post("/batches")
def launch_batch(req: LaunchRequest, admin: CurrentAdmin) -> dict[str, Any]:
    return launch(req)


@router.get("/batches")
def list_batches(admin: EvalReader) -> dict[str, Any]:
    return {"batches": store.batches()}


EPISODE_REQUESTS_GUESS = 40  # requests per episode when a batch has none finished yet


class RetryRequest(BaseModel):
    new_batch: str = Field(pattern=r"^[a-z0-9][a-z0-9-]{0,39}$")
    confirm: bool = False


def retry(batch: str, req: RetryRequest) -> dict[str, Any]:
    """Run a batch's errored episodes again as a new batch, with their original specs (scenario,
    condition, repeat, limits), so the report can merge the two (`report --batch a,b`). Without
    `confirm` it only returns the estimate (rule 2.3.2: no spend without an explicit yes)."""
    if req.new_batch == batch:
        raise HTTPException(422, "the new batch needs its own name")
    specs = store.errored_specs(batch)
    if not specs:
        raise HTTPException(404, "no errored episodes in this batch")
    per = next((b["requests_per_episode"] for b in store.progress() if b["batch"] == batch), None)
    estimate = {
        "batch": batch,
        "new_batch": req.new_batch,
        "episodes": len(specs),
        "estimated_requests": round(len(specs) * (per or EPISODE_REQUESTS_GUESS)),
    }
    if not req.confirm:
        return {**estimate, "queued": 0, "confirm_needed": True}
    queue = DBOS.retrieve_queue(EVAL_QUEUE)
    if queue is None:
        raise HTTPException(503, "eval queue not registered")
    queued = 0
    for old in specs:
        spec = EpisodeSpec.model_validate(old)
        spec = spec.model_copy(
            update={
                "batch": req.new_batch,
                "episode_id": episode_id(
                    req.new_batch, spec.scenario.id, spec.condition, spec.repeat
                ),
            }
        )
        spec_json = spec.model_dump(mode="json")
        if not store.add_queued(spec_json):
            continue
        with SetWorkflowID(spec.episode_id):
            queue.enqueue(eval_episode, spec_json)
        queued += 1
    log.info(
        "eval episodes retried",
        extra={"batch": batch, "new_batch": req.new_batch, "queued": queued},
    )
    return {**estimate, "queued": queued, "confirm_needed": False}


@router.post("/batches/{batch}/retry")
def retry_errored(batch: str, req: RetryRequest, admin: CurrentAdmin) -> dict[str, Any]:
    return retry(batch, req)


@router.get("/batches/{batch}")
def export_batch(batch: str, admin: EvalReader) -> dict[str, Any]:
    episodes = store.batch_episodes(batch)
    if not episodes:
        raise HTTPException(404, "no such batch")
    return {"batch": batch, "episodes": episodes}


@router.get("/evidence")
def evidence(admin: EvalReader) -> dict[str, Any]:
    return store.production_evidence()
