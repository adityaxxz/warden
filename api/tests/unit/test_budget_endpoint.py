from datetime import UTC, datetime

from warden.llm.budget import ProviderLimits
from warden.llm.fake import FakeLLM
from warden.llm.ledger import InMemoryLedger
from warden.llm.router import LLMRouter
from warden.llm.runtime import set_router
from warden.main import budget


def test_budget_endpoint_reports_each_provider() -> None:
    limits = {
        "gemini": ProviderLimits(
            provider="gemini",
            rpm=15,
            rpd=500,
            pool_daily_requests={"user_jobs": 100, "eval_dev": 350},
        )
    }
    ledger = InMemoryLedger(limits)
    set_router(LLMRouter({"gemini": FakeLLM(name="gemini")}, ledger))
    try:
        ledger.reserve("gemini", "user", 100, datetime.now(UTC))
        body = budget()
    finally:
        set_router(None)
    g = body["providers"]["gemini"]
    assert g["day"]["requests"] == {"used": 1, "limit": 500}
    assert g["pools"]["user_jobs"]["requests"] == {"used": 1, "reserved": 100, "remaining": 99}
    assert g["pools"]["eval_dev"]["requests"]["remaining"] == 350
