"""Postgres ledger against local Postgres: booking, limits, settle, provider blocks."""

import subprocess
import sys
import uuid
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from sqlalchemy import delete

from warden.db.models import LLMProviderState, LLMUsage
from warden.db.session import new_session
from warden.llm.budget import BudgetDecision, ProviderLimits, QuotaCalendar
from warden.llm.ledger import PostgresLedger, Reservation
from warden.llm.types import RateLimited, RateLimitSnapshot, Usage

pytestmark = pytest.mark.integration
API_DIR = Path(__file__).resolve().parents[2]


@pytest.fixture(scope="module", autouse=True)
def migrated() -> None:
    proc = subprocess.run(
        [sys.executable, "-m", "alembic", "upgrade", "head"],
        cwd=API_DIR,
        capture_output=True,
        text=True,
        check=False,
    )
    if proc.returncode != 0:
        pytest.skip(f"Postgres not reachable or migration failed: {proc.stderr[-500:]}")


@pytest.fixture
def ledger() -> Iterator[PostgresLedger]:
    # A unique provider name per test keeps rows isolated from other tests and real usage.
    name = f"t{uuid.uuid4().hex[:10]}"
    lim = ProviderLimits(
        provider=name,
        rpm=10,
        rpd=100,
        tpm=5_000,
        pool_daily_requests={"user_jobs": 2, "eval_dev": 50},
    )
    led = PostgresLedger({name: lim}, QuotaCalendar())
    yield led
    with new_session() as s, s.begin():
        s.execute(delete(LLMUsage).where(LLMUsage.provider == name))
        s.execute(delete(LLMProviderState).where(LLMProviderState.provider == name))


def name_of(ledger: PostgresLedger) -> str:
    return next(iter(ledger.limits))


def test_books_until_pool_reservation_is_used(ledger: PostgresLedger) -> None:
    p = name_of(ledger)
    now = datetime.now(UTC)
    assert isinstance(ledger.reserve(p, "user", 100, now), Reservation)
    assert isinstance(ledger.reserve(p, "user", 100, now), Reservation)
    third = ledger.reserve(p, "user", 100, now)
    assert isinstance(third, BudgetDecision) and third.scope == "day"
    # eval/dev pool is separate
    assert isinstance(ledger.reserve(p, "dev", 100, now), Reservation)


def test_minute_limit_then_next_minute(ledger: PostgresLedger) -> None:
    p = name_of(ledger)
    now = datetime(2026, 12, 1, 12, 0, 5, tzinfo=UTC)
    for _ in range(9):  # rpm 10 minus headroom 1
        assert isinstance(ledger.reserve(p, "eval", 10, now), Reservation)
    blocked = ledger.reserve(p, "eval", 10, now)
    assert isinstance(blocked, BudgetDecision) and blocked.scope == "minute"
    later = now + timedelta(minutes=1)
    assert isinstance(ledger.reserve(p, "eval", 10, later), Reservation)


def test_a_released_call_is_back_in_the_days_budget(ledger: PostgresLedger) -> None:
    p = name_of(ledger)
    first, second = ledger.reserve(p, "user", 100), ledger.reserve(p, "user", 100)
    assert isinstance(first, Reservation) and isinstance(second, Reservation)
    ledger.release(second)
    report = ledger.report()[p]
    assert report["day"]["requests"]["used"] == 1 and report["day"]["tokens"]["used"] == 100
    assert report["minute"]["requests"]["used"] == 2  # it was sent, so the pace still counts it
    assert isinstance(ledger.reserve(p, "user", 100), Reservation)  # the pool of 2 has room


def test_settle_corrects_tokens(ledger: PostgresLedger) -> None:
    p = name_of(ledger)
    res = ledger.reserve(p, "user", 1_000)
    assert isinstance(res, Reservation)
    ledger.settle(res, Usage(input_tokens=300, output_tokens=50, total_tokens=350))
    report = ledger.report()[p]
    assert report["day"]["tokens"]["used"] == 350
    assert report["minute"]["tokens"]["used"] == 350
    assert report["pools"]["user_jobs"]["requests"] == {"used": 1, "reserved": 2, "remaining": 1}


def test_provider_429_and_headers_block(ledger: PostgresLedger) -> None:
    p = name_of(ledger)
    now = datetime.now(UTC)
    ledger.observe_rate_limited(RateLimited(p, "minute", 30), now)
    d = ledger.reserve(p, "user", 10, now)
    assert isinstance(d, BudgetDecision) and d.scope == "blocked"
    assert d.retry_at is not None and abs((d.retry_at - now).total_seconds() - 30) < 1

    snap = RateLimitSnapshot(remaining_requests_day=0, reset_requests_s=600)
    ledger.observe_snapshot(p, snap, now)
    d2 = ledger.reserve(p, "user", 10, now)
    assert isinstance(d2, BudgetDecision) and d2.retry_at is not None
    assert (d2.retry_at - now).total_seconds() > 590  # the longer block wins
    assert ledger.report(now)[p]["last_rate_limit_headers"]["remaining_requests_day"] == 0
