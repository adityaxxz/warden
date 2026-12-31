"""Pure budget rules: given current usage and limits, may this call go now, and if not, when?

No I/O here, so every rule is unit-testable. The Postgres ledger (ledger.py) and the in-memory
ledger (tests, dev) both call `check_budget`.
"""

from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Literal
from zoneinfo import ZoneInfo

from warden.config import Settings
from warden.llm.types import Purpose

Pool = Literal["user_jobs", "eval_dev"]
# "demo" is the pre-3.8 name of "user", kept so ledger rows written before the rename still map.
POOL_OF: dict[str, Pool] = {
    "user": "user_jobs",
    "eval": "eval_dev",
    "dev": "eval_dev",
    "demo": "user_jobs",
}
Scope = Literal["minute", "day", "blocked", "request"]


@dataclass(frozen=True)
class ProviderLimits:
    provider: str
    rpm: int
    rpd: int
    tpm: int | None = None
    tpd: int | None = None
    max_request_tokens: int | None = None
    pool_daily_requests: dict[Pool, int] | None = None
    pool_daily_tokens: dict[Pool, int] | None = None
    reset_tz: str = "UTC"
    rpm_headroom: int = 1

    @property
    def effective_rpm(self) -> int:
        return max(1, self.rpm - self.rpm_headroom)


@dataclass(frozen=True)
class QuotaCalendar:
    """Window boundaries. Real use: minutes and provider-local days. Tests shrink the 'day'."""

    minute_seconds: int = 60
    day_seconds: int | None = None  # None means real calendar days in the provider's timezone

    def minute_start(self, now: datetime) -> datetime:
        epoch = int(now.timestamp())
        return datetime.fromtimestamp(epoch - epoch % self.minute_seconds, UTC)

    def next_minute(self, now: datetime) -> datetime:
        return self.minute_start(now) + timedelta(seconds=self.minute_seconds)

    def day_start(self, now: datetime, tz: str) -> datetime:
        if self.day_seconds is not None:
            epoch = int(now.timestamp())
            return datetime.fromtimestamp(epoch - epoch % self.day_seconds, UTC)
        local = now.astimezone(ZoneInfo(tz))
        midnight = local.replace(hour=0, minute=0, second=0, microsecond=0)
        return midnight.astimezone(UTC)

    def next_day(self, now: datetime, tz: str) -> datetime:
        if self.day_seconds is not None:
            return self.day_start(now, tz) + timedelta(seconds=self.day_seconds)
        local = now.astimezone(ZoneInfo(tz))
        tomorrow = (local + timedelta(days=1)).replace(hour=0, minute=0, second=0, microsecond=0)
        return tomorrow.astimezone(UTC)  # zoneinfo handles DST correctly here


@dataclass(frozen=True)
class UsageSnapshot:
    """Usage in the current windows. Minute and day totals are across all purposes."""

    minute_requests: int = 0
    minute_tokens: int = 0
    day_requests: int = 0
    day_tokens: int = 0
    pool_day_requests: dict[Pool, int] = field(default_factory=lambda: {})
    pool_day_tokens: dict[Pool, int] = field(default_factory=lambda: {})
    blocked_until: datetime | None = None


@dataclass(frozen=True)
class BudgetDecision:
    allowed: bool
    reason: str = "ok"
    scope: Scope | None = None
    # When to try again; None means "never" (the request itself is too large).
    retry_at: datetime | None = None


def check_budget(
    limits: ProviderLimits,
    usage: UsageSnapshot,
    *,
    est_tokens: int,
    purpose: Purpose,
    now: datetime,
    calendar: QuotaCalendar,
) -> BudgetDecision:
    pool = POOL_OF[purpose]

    if limits.max_request_tokens is not None and est_tokens > limits.max_request_tokens:
        return BudgetDecision(
            False,
            f"request ~{est_tokens} tokens exceeds per-request cap {limits.max_request_tokens}",
            "request",
            None,
        )
    if usage.blocked_until is not None and usage.blocked_until > now:
        return BudgetDecision(
            False, "provider signalled quota exhaustion", "blocked", usage.blocked_until
        )

    next_day = calendar.next_day(now, limits.reset_tz)
    if limits.pool_daily_requests is not None:
        cap = limits.pool_daily_requests.get(pool, 0)
        if usage.pool_day_requests.get(pool, 0) + 1 > cap:
            return BudgetDecision(
                False, f"daily {pool} request reservation ({cap}) used", "day", next_day
            )
    if usage.day_requests + 1 > limits.rpd:
        return BudgetDecision(False, f"daily request limit ({limits.rpd}) reached", "day", next_day)
    if limits.pool_daily_tokens is not None:
        cap = limits.pool_daily_tokens.get(pool, 0)
        if usage.pool_day_tokens.get(pool, 0) + est_tokens > cap:
            return BudgetDecision(
                False, f"daily {pool} token reservation ({cap}) used", "day", next_day
            )
    if limits.tpd is not None and usage.day_tokens + est_tokens > limits.tpd:
        return BudgetDecision(False, f"daily token limit ({limits.tpd}) reached", "day", next_day)

    next_minute = calendar.next_minute(now)
    if usage.minute_requests + 1 > limits.effective_rpm:
        return BudgetDecision(
            False,
            f"per-minute request limit ({limits.effective_rpm}) reached",
            "minute",
            next_minute,
        )
    if limits.tpm is not None and usage.minute_tokens + est_tokens > limits.tpm:
        return BudgetDecision(
            False, f"per-minute token limit ({limits.tpm}) reached", "minute", next_minute
        )

    return BudgetDecision(True)


def limits_from_settings(s: Settings) -> dict[str, ProviderLimits]:
    return {
        "gemini": ProviderLimits(
            provider="gemini",
            rpm=s.gemini_rpm,
            tpm=s.gemini_tpm,
            rpd=s.gemini_rpd,
            pool_daily_requests={
                "user_jobs": s.gemini_daily_requests_user_jobs,
                "eval_dev": s.gemini_daily_requests_eval_dev,
            },
            reset_tz=s.gemini_reset_tz,
            rpm_headroom=s.rpm_headroom,
        ),
        "groq": ProviderLimits(
            provider="groq",
            rpm=s.groq_rpm,
            tpm=s.groq_tpm,
            rpd=s.groq_rpd,
            tpd=s.groq_tpd,
            max_request_tokens=s.groq_tpm,
            pool_daily_tokens={
                "user_jobs": s.groq_daily_tokens_user_jobs,
                "eval_dev": s.groq_daily_tokens_eval_dev,
            },
            reset_tz=s.groq_reset_tz,
            rpm_headroom=s.rpm_headroom,
        ),
        # D-66: one daily counter for all of OpenRouter's free models, reset at midnight UTC.
        "openrouter": ProviderLimits(
            provider="openrouter",
            rpm=s.openrouter_rpm,
            rpd=s.openrouter_rpd,
            rpm_headroom=s.rpm_headroom,
        ),
        # Advisor (D-28): its own model, so its own free-tier quota, separate from "gemini".
        "advisor": ProviderLimits(
            provider="advisor",
            rpm=s.advisor_rpm,
            tpm=s.advisor_tpm,
            rpd=s.advisor_rpd,
            reset_tz=s.gemini_reset_tz,
            rpm_headroom=s.rpm_headroom,
        ),
        # FakeLLM: effectively unlimited, but still flows through the ledger in tests.
        "fake": ProviderLimits(provider="fake", rpm=10_000, rpd=10_000_000),
    }
