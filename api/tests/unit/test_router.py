from datetime import UTC, datetime

import pytest

from warden.llm.budget import ProviderLimits, QuotaCalendar
from warden.llm.fake import FakeLLM
from warden.llm.ledger import InMemoryLedger
from warden.llm.router import LLMRouter, RouteChoice, RouteWait
from warden.llm.types import LLMRequest, Message, RateLimited, RequestTooLarge

NOW = datetime(2026, 12, 1, 18, 30, 15, tzinfo=UTC)


def limits(gemini_demo: int = 100) -> dict[str, ProviderLimits]:
    return {
        "gemini": ProviderLimits(
            provider="gemini",
            rpm=15,
            rpd=500,
            pool_daily_requests={"user_jobs": gemini_demo, "eval_dev": 350},
            reset_tz="America/Los_Angeles",
        ),
        "groq": ProviderLimits(
            provider="groq",
            rpm=30,
            rpd=1000,
            tpm=8_000,
            tpd=200_000,
            max_request_tokens=8_000,
            pool_daily_tokens={"user_jobs": 50_000, "eval_dev": 150_000},
        ),
    }


def make_router(gemini_demo: int = 100) -> tuple[LLMRouter, InMemoryLedger]:
    ledger = InMemoryLedger(limits(gemini_demo), QuotaCalendar())
    providers = {"gemini": FakeLLM(name="gemini"), "groq": FakeLLM(name="groq")}
    return LLMRouter(providers, ledger, groq_fallback_max_tokens=7_000), ledger


def req(words: int = 20, max_out: int = 256) -> LLMRequest:
    """'word ' is about one real token per word for both tokenizers."""
    return LLMRequest(
        messages=[Message(role="user", content="word " * words)], max_output_tokens=max_out
    )


def test_prefers_gemini() -> None:
    router, _ = make_router()
    out = router.plan(req(), purpose="user", policy="prefer_gemini_with_groq_fallback", now=NOW)
    assert isinstance(out, RouteChoice)
    assert out.provider == "gemini"


def test_falls_back_to_groq_when_gemini_demo_pool_is_spent() -> None:
    router, _ = make_router(gemini_demo=1)
    first = router.plan(req(), purpose="user", policy="prefer_gemini_with_groq_fallback", now=NOW)
    second = router.plan(req(), purpose="user", policy="prefer_gemini_with_groq_fallback", now=NOW)
    assert isinstance(first, RouteChoice) and first.provider == "gemini"
    assert isinstance(second, RouteChoice) and second.provider == "groq"


def test_no_groq_fallback_above_7k_tokens_waits_for_gemini_reset() -> None:
    router, _ = make_router(gemini_demo=0)
    big = req(words=7_000, max_out=512)  # ~7.5K tokens on Groq's tokenizer
    out = router.plan(big, purpose="user", policy="prefer_gemini_with_groq_fallback", now=NOW)
    assert isinstance(out, RouteWait)
    assert out.until == datetime(2026, 12, 2, 8, 0, tzinfo=UTC)


def test_pinned_model_never_falls_back() -> None:
    router, _ = make_router(gemini_demo=0)
    out = router.plan(req(), purpose="user", policy="pinned_model", pinned="gemini", now=NOW)
    assert isinstance(out, RouteWait)


def test_evals_must_be_pinned() -> None:
    router, _ = make_router()
    with pytest.raises(ValueError, match="never mix models"):
        router.plan(req(), purpose="eval", policy="prefer_gemini_with_groq_fallback", now=NOW)


def test_context_budget_is_enforced() -> None:
    router, _ = make_router()
    with pytest.raises(RequestTooLarge):
        router.plan(
            req(words=6_000),
            purpose="eval",
            policy="pinned_model",
            pinned="gemini",
            max_context_tokens=6_000,
            now=NOW,
        )


def test_pinned_groq_rejects_oversized_requests_locally() -> None:
    router, _ = make_router()
    with pytest.raises(RequestTooLarge):
        router.plan(req(words=9_000), purpose="eval", policy="pinned_model", pinned="groq", now=NOW)


def test_provider_429_blocks_until_given_time_then_reroutes() -> None:
    router, ledger = make_router()
    ledger.observe_rate_limited(RateLimited("gemini", "minute", 30), now=NOW)
    out = router.plan(req(), purpose="user", policy="prefer_gemini_with_groq_fallback", now=NOW)
    assert isinstance(out, RouteChoice) and out.provider == "groq"
    pinned = router.plan(req(), purpose="user", policy="pinned_model", pinned="gemini", now=NOW)
    assert isinstance(pinned, RouteWait)
    assert (pinned.until - NOW).total_seconds() == 30


def test_settle_replaces_estimate_with_real_usage() -> None:
    from warden.llm.types import Usage

    router, ledger = make_router()
    out = router.plan(req(), purpose="user", policy="pinned_model", pinned="groq", now=NOW)
    assert isinstance(out, RouteChoice)
    ledger.settle(out.reservation, Usage(input_tokens=10, output_tokens=5, total_tokens=15))
    report = ledger.report(now=NOW)
    assert report["groq"]["day"]["tokens"]["used"] == 15
    assert report["groq"]["pools"]["user_jobs"]["tokens"]["used"] == 15
