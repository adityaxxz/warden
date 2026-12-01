"""Live smoke test: ONE real request per provider. Spends real free-tier quota.

Skipped unless WARDEN_LIVE_SMOKE=1. Never runs in CI. Uses the Postgres ledger on the test
database (local) and records both responses to cassettes.

    WARDEN_LIVE_SMOKE=1 uv run pytest tests/smoke -s
"""

import os
import subprocess
import sys
from pathlib import Path

import pytest

from warden.config import Settings
from warden.llm.ledger import Reservation
from warden.llm.router import RouteChoice
from warden.llm.runtime import build_router
from warden.llm.types import LLMRequest, Message, ProviderName

pytestmark = [
    pytest.mark.live,
    pytest.mark.skipif(
        os.environ.get("WARDEN_LIVE_SMOKE") != "1", reason="set WARDEN_LIVE_SMOKE=1"
    ),
]
API_DIR = Path(__file__).resolve().parents[2]


@pytest.fixture(scope="module", autouse=True)
def migrated() -> None:
    subprocess.run(
        [sys.executable, "-m", "alembic", "upgrade", "head"],
        cwd=API_DIR,
        check=True,
        capture_output=True,
    )


@pytest.mark.parametrize("provider", ["gemini", "groq"])
def test_one_real_call(provider: ProviderName) -> None:
    router = build_router(Settings(llm_cassette_mode="record"))
    request = LLMRequest(
        messages=[
            Message(
                role="system", content="You are a terse assistant. Reply in at most five words."
            ),
            Message(role="user", content="Say hello to Warden."),
        ],
        max_output_tokens=256,
    )
    plan = router.plan(request, purpose="dev", policy="pinned_model", pinned=provider)
    assert isinstance(plan, RouteChoice), plan
    resp = router.providers[provider].generate(request)
    router.ledger.settle(plan.reservation, resp.usage)
    if resp.rate_limits is not None:
        router.ledger.observe_snapshot(provider, resp.rate_limits)

    assert isinstance(plan.reservation, Reservation)
    print(
        f"\n[{provider}] model={resp.model} text={resp.text!r} finish={resp.finish_reason} "
        f"estimate={plan.est_tokens} usage={resp.usage.model_dump()} "
        f"rate_limits={resp.rate_limits.model_dump() if resp.rate_limits else None}"
    )
    assert resp.text.strip()
    assert resp.usage.total_tokens > 0
