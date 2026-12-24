"""The durable-wait path end to end, in-process with real DBOS on local Postgres and FakeLLM.

The "day" is shrunk to a few seconds so the quota reset can be observed: the first call spends the
whole daily reservation, the second must durably sleep until the window rolls over, then succeed.
"""

import time
from collections.abc import Iterator
from datetime import UTC, datetime

import pytest
from dbos import DBOS, SetWorkflowID

from warden.llm import queue as llm_queue
from warden.llm.budget import ProviderLimits, QuotaCalendar
from warden.llm.fake import FakeLLM
from warden.llm.ledger import InMemoryLedger
from warden.llm.router import LLMRouter
from warden.llm.runtime import set_router
from warden.llm.types import LLMError, LLMRequest, LLMResponse, Message, ProviderError

pytestmark = pytest.mark.integration

DAY_SECONDS = 6


@pytest.fixture
def fake_router() -> Iterator[FakeLLM]:
    fake = FakeLLM(lambda req, i: _reply(i), name="gemini")
    limits = {
        "gemini": ProviderLimits(
            provider="gemini", rpm=100, rpd=100, pool_daily_requests={"user_jobs": 1, "eval_dev": 1}
        )
    }
    router = LLMRouter(
        {"gemini": fake}, InMemoryLedger(limits, QuotaCalendar(day_seconds=DAY_SECONDS))
    )
    set_router(router)
    yield fake
    set_router(None)


def _reply(i: int):
    from warden.llm.types import LLMResponse

    return LLMResponse(provider="gemini", model="fake", text=f"reply {i}")


def _request() -> dict[str, object]:
    return LLMRequest(
        messages=[Message(role="user", content="hello")], max_output_tokens=16
    ).model_dump(mode="json")


def test_quota_exhaustion_becomes_durable_wait_until_reset(
    dbos_runtime: None, fake_router: FakeLLM
) -> None:
    # Start just after a window boundary so the first call and the second plan share a window.
    while int(time.time()) % DAY_SECONDS != 0:
        time.sleep(0.05)
    started = time.monotonic()

    with SetWorkflowID(f"llm-wait-a-{time.time_ns()}"):
        first = DBOS.start_workflow(
            llm_queue.llm_call, _request(), "user", "pinned_model", "gemini"
        )
    assert first.get_result()["text"] == "reply 0"

    wf_id = f"llm-wait-b-{time.time_ns()}"
    with SetWorkflowID(wf_id):
        second = DBOS.start_workflow(
            llm_queue.llm_call, _request(), "user", "pinned_model", "gemini"
        )
    out = second.get_result()
    elapsed = time.monotonic() - started

    assert out["text"] == "reply 1"
    assert elapsed >= DAY_SECONDS - 1, f"second call should wait for the reset, took {elapsed:.1f}s"
    assert len(fake_router.requests) == 2  # the wait never spent a provider call

    steps = [s["function_name"].rsplit(".", 1)[-1] for s in DBOS.list_workflow_steps(wf_id)]
    assert "sleep" in steps, steps
    assert steps.count("plan_step") == 2, steps  # planned, slept, re-planned


def test_status_endpoint_shape_from_ledger(fake_router: FakeLLM) -> None:
    from warden.llm.runtime import get_router

    report = get_router().ledger.report(datetime.now(UTC))
    assert "gemini" in report
    assert set(report["gemini"]) >= {"day", "minute", "pools", "blocked_until"}


def test_a_raised_cap_applies_at_the_next_recheck_not_at_the_reset(
    dbos_runtime: None, fake_router: FakeLLM, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Eval 2026-12-09: a call waiting for quota slept until the reset, so raising the cap (or
    # switching keys) did nothing until the next day. Now the wait re-checks every few minutes.
    from warden.config import get_settings

    monkeypatch.setenv("LLM_BUDGET_RECHECK_S", "1")
    get_settings.cache_clear()
    long_day = 600
    limits = {
        "gemini": ProviderLimits(
            provider="gemini", rpm=100, rpd=100, pool_daily_requests={"user_jobs": 1, "eval_dev": 1}
        )
    }
    set_router(
        LLMRouter(
            {"gemini": fake_router}, InMemoryLedger(limits, QuotaCalendar(day_seconds=long_day))
        )
    )
    with SetWorkflowID(f"llm-recheck-a-{time.time_ns()}"):
        DBOS.start_workflow(
            llm_queue.llm_call, _request(), "user", "pinned_model", "gemini"
        ).get_result()
    started = time.monotonic()
    with SetWorkflowID(f"llm-recheck-b-{time.time_ns()}"):
        waiting = DBOS.start_workflow(
            llm_queue.llm_call, _request(), "user", "pinned_model", "gemini"
        )
    time.sleep(1.5)
    raised = {
        "gemini": ProviderLimits(
            provider="gemini", rpm=100, rpd=100, pool_daily_requests={"user_jobs": 5, "eval_dev": 5}
        )
    }
    set_router(  # the cap is raised (a new ledger stands in for the restarted API's config)
        LLMRouter(
            {"gemini": fake_router}, InMemoryLedger(raised, QuotaCalendar(day_seconds=long_day))
        )
    )
    assert waiting.get_result()["text"].startswith("reply")
    assert time.monotonic() - started < 30, "the raised cap should apply at the next re-check"
    get_settings.cache_clear()


# --- D-63: a call that may only wait so long -----------------------------------------------------


@pytest.fixture
def quick_retries(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    from warden.config import get_settings

    monkeypatch.setenv("LLM_TRANSIENT_RETRY_BASE_S", "0.01")
    monkeypatch.setenv("LLM_TRANSIENT_RETRIES", "0")  # patience decides, not the usual count
    get_settings.cache_clear()
    yield
    monkeypatch.undo()
    get_settings.cache_clear()


def _advisor(script: list[LLMResponse | LLMError | str], rpd: int = 20) -> InMemoryLedger:
    limits = {"advisor": ProviderLimits(provider="advisor", rpm=1000, rpd=rpd)}
    ledger = InMemoryLedger(limits, QuotaCalendar())
    set_router(LLMRouter({"advisor": FakeLLM(script, name="advisor")}, ledger))
    return ledger


def _ask(patience_s: float) -> dict[str, object]:
    with SetWorkflowID(f"llm-patience-{time.time_ns()}"):
        return DBOS.start_workflow(
            llm_queue.llm_call, _request(), "dev", "pinned_model", "advisor", None, patience_s
        ).get_result()


def _used_today(ledger: InMemoryLedger) -> int:
    return ledger.report()["advisor"]["day"]["requests"]["used"]


def test_an_overloaded_model_is_tried_again_and_refusals_cost_no_quota(
    dbos_runtime: None, quick_retries: None
) -> None:
    busy = ProviderError("gemini HTTP 503: high demand", transient=True)
    ledger = _advisor([busy, busy, "the review"])
    try:
        assert _ask(30.0)["text"] == "the review"
        assert _used_today(ledger) == 1  # not 3: a refused call used none of the 20 a day
    finally:
        set_router(None)


def test_a_timeout_keeps_its_booking_and_patience_runs_out(
    dbos_runtime: None, quick_retries: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    from warden.config import get_settings

    monkeypatch.setenv("LLM_TRANSIENT_RETRY_BASE_S", "0.4")
    get_settings.cache_clear()
    slow = ProviderError("advisor: transport error: ReadTimeout", transient=True)
    ledger = _advisor([slow] * 9)
    try:
        with pytest.raises(Exception, match="ReadTimeout"):
            _ask(1.0)  # 0.4 s, then 1.2 s more would be too long
        assert _used_today(ledger) == 2  # the provider may have counted both
    finally:
        set_router(None)


def test_a_patient_call_never_waits_for_tomorrows_quota(
    dbos_runtime: None, quick_retries: None
) -> None:
    _advisor(["first", "never asked"], rpd=1)
    try:
        assert _ask(30.0)["text"] == "first"
        started = time.monotonic()
        with pytest.raises(Exception, match="not within 30 s"):
            _ask(30.0)
        assert time.monotonic() - started < 10
    finally:
        set_router(None)
