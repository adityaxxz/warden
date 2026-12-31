"""Durable LLM calls: every call goes through `llm_call`, a DBOS workflow.

1. A step asks the router for a provider. The ledger books the estimate, or says when to retry.
2. No budget left: the workflow does a durable DBOS.sleep until the reset, re-checking at least
   every `llm_budget_recheck_s` (a raised cap applies without cancelling anything). A rate limit
   becomes just another durable wait, surviving restarts and deploys.
3. The HTTP call runs as a child workflow on that provider's rate-limited DBOS queue, kept one
   below the provider's RPM. This guards against bursts even across processes.
4. A step settles the ledger with real usage, or records the provider's 429 as a block.
"""

import logging
import re
import time
from datetime import UTC, datetime
from typing import Any

from dbos import DBOS, Queue

from warden.config import Settings, get_settings
from warden.llm.ledger import Reservation
from warden.llm.router import Policy, RouteWait
from warden.llm.runtime import get_router
from warden.llm.types import (
    LLMError,
    LLMRequest,
    LLMResponse,
    ProviderError,
    ProviderName,
    Purpose,
    RateLimited,
)

log = logging.getLogger(__name__)

MAX_RATE_LIMITED_RETRIES = 5

QUEUE_NAMES: dict[str, str] = {
    "gemini": "llm_gemini",
    "groq": "llm_groq",
    "openrouter": "llm_openrouter",
    "advisor": "llm_advisor",
    "fake": "llm_fake",
}


def register_llm_queues(settings: Settings) -> None:
    """Persist queue config in the DBOS system database. Call once, right after DBOS.launch().

    Limits sit one below each provider's RPM, so the queue alone can never exceed it.
    """
    DBOS.register_queue(
        QUEUE_NAMES["gemini"],
        limiter={"limit": settings.gemini_rpm - settings.rpm_headroom, "period": 60},
    )
    DBOS.register_queue(
        QUEUE_NAMES["groq"],
        limiter={"limit": settings.groq_rpm - settings.rpm_headroom, "period": 60},
    )
    DBOS.register_queue(
        QUEUE_NAMES["openrouter"],
        limiter={"limit": settings.openrouter_rpm - settings.rpm_headroom, "period": 60},
    )
    DBOS.register_queue(
        QUEUE_NAMES["advisor"],
        limiter={"limit": max(1, settings.advisor_rpm - settings.rpm_headroom), "period": 60},
    )
    DBOS.register_queue(QUEUE_NAMES["fake"])


def _queue(provider: str) -> Queue:
    q = DBOS.retrieve_queue(QUEUE_NAMES[provider])
    if q is None:
        raise LLMError(f"queue for {provider} not registered; call register_llm_queues at startup")
    return q


@DBOS.step()
def plan_step(
    req: dict[str, Any],
    purpose: Purpose,
    policy: Policy,
    pinned: ProviderName | None,
    max_context_tokens: int | None,
) -> dict[str, Any]:
    out = get_router().plan(
        LLMRequest.model_validate(req),
        purpose=purpose,
        policy=policy,
        pinned=pinned,
        max_context_tokens=max_context_tokens,
    )
    if isinstance(out, RouteWait):
        seconds = max(1.0, (out.until - datetime.now(UTC)).total_seconds())
        return {
            "kind": "wait",
            "seconds": seconds,
            "until": out.until.isoformat(),
            "reason": out.reason,
        }
    return {
        "kind": "call",
        "provider": out.provider,
        "reservation": out.reservation.model_dump(mode="json"),
    }


@DBOS.step()
def generate_step(provider: ProviderName, req: dict[str, Any]) -> dict[str, Any]:
    p = get_router().providers[provider]
    started = time.monotonic()
    try:
        resp = p.generate(LLMRequest.model_validate(req))
    except RateLimited as e:
        return {
            "rate_limited": {
                "provider": e.provider,
                "scope": e.scope,
                "retry_after_s": e.retry_after_s,
            }
        }
    except ProviderError as e:
        return {
            "error": f"{type(e).__name__}: {e}",
            "transient": e.transient,
            "took_s": round(time.monotonic() - started, 1),
        }
    except LLMError as e:
        return {"error": f"{type(e).__name__}: {e}"}
    return {"ok": resp.model_dump(mode="json")}


@DBOS.workflow()
def provider_call_workflow(provider: ProviderName, req: dict[str, Any]) -> dict[str, Any]:
    return generate_step(provider, req)


@DBOS.step()
def settle_step(reservation: dict[str, Any], outcome: dict[str, Any]) -> None:
    ledger = get_router().ledger
    res = Reservation.model_validate(reservation)
    if "ok" in outcome:
        resp = LLMResponse.model_validate(outcome["ok"])
        ledger.settle(res, resp.usage)
        if resp.rate_limits is not None:
            ledger.observe_snapshot(res.provider, resp.rate_limits)
        log.info(
            "llm call settled",
            extra={
                "provider": res.provider,
                "purpose": res.purpose,
                "est_tokens": res.est_tokens,
                "total_tokens": resp.usage.total_tokens,
                "from_cassette": resp.from_cassette,
            },
        )
    elif "rate_limited" in outcome:
        rl = outcome["rate_limited"]
        ledger.observe_rate_limited(RateLimited(rl["provider"], rl["scope"], rl["retry_after_s"]))
        log.warning("llm rate limited by provider", extra=rl)


_REFUSED = re.compile(r"\bHTTP 5\d\d\b")  # a server error; a timeout may have used quota


@DBOS.step()
def release_step(reservation: dict[str, Any]) -> None:
    get_router().ledger.release(Reservation.model_validate(reservation))


@DBOS.workflow()
def llm_call(
    req: dict[str, Any],
    purpose: Purpose,
    policy: Policy,
    pinned: ProviderName | None = None,
    max_context_tokens: int | None = None,
    patience_s: float | None = None,
) -> dict[str, Any]:
    """`patience_s` (D-63): a call someone can do without. It keeps trying an overloaded model for
    at most this long, waits and tries together, and then fails instead of waiting for quota."""
    rate_limited = 0
    transient = 0
    waited = 0.0  # from recorded durations only, so a recovered workflow decides the same
    settings = get_settings()
    while True:
        plan = plan_step(req, purpose, policy, pinned, max_context_tokens)
        if plan["kind"] == "wait":
            if patience_s is not None:
                if waited + plan["seconds"] > patience_s:
                    raise LLMError(f"not within {patience_s:.0f} s: {plan['reason']}")
                waited += plan["seconds"]
            log.info(
                "llm budget wait",
                extra={"until": plan["until"], "reason": plan["reason"], "purpose": purpose},
            )
            DBOS.sleep(min(plan["seconds"], settings.llm_budget_recheck_s))
            continue
        provider: ProviderName = plan["provider"]
        handle = _queue(provider).enqueue(provider_call_workflow, provider, req)
        outcome = handle.get_result()
        settle_step(plan["reservation"], outcome)
        if "ok" in outcome:
            return outcome["ok"]
        if "rate_limited" in outcome:
            rate_limited += 1
            if rate_limited > MAX_RATE_LIMITED_RETRIES:
                raise LLMError(f"gave up after {rate_limited} provider rate limits")
            continue
        retry = transient < settings.llm_transient_retries
        wait_s = settings.llm_transient_retry_base_s * 3**transient
        if patience_s is not None and outcome.get("transient"):
            if _REFUSED.search(outcome["error"]):
                release_step(plan["reservation"])
            wait_s = min(wait_s, 60.0)
            waited += outcome.get("took_s", 0.0) + wait_s
            retry = waited <= patience_s
        if outcome.get("transient") and retry:
            transient += 1
            log.warning(
                "llm transient error, retrying",
                extra={
                    "provider": provider,
                    "attempt": transient,
                    "wait_s": wait_s,
                    "error": outcome["error"][:200],
                },
            )
            DBOS.sleep(wait_s)
            continue
        raise LLMError(outcome["error"])


def call_llm(
    request: LLMRequest,
    *,
    purpose: Purpose,
    policy: Policy,
    pinned: ProviderName | None = None,
    max_context_tokens: int | None = None,
    patience_s: float | None = None,
) -> LLMResponse:
    """Typed entry point. Call from inside a workflow (runs as a durable child workflow)."""
    out = llm_call(
        request.model_dump(mode="json"), purpose, policy, pinned, max_context_tokens, patience_s
    )
    return LLMResponse.model_validate(out)
