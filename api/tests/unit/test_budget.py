from datetime import UTC, datetime

from warden.llm.budget import ProviderLimits, QuotaCalendar, UsageSnapshot, check_budget

NOW = datetime(2026, 12, 1, 18, 30, 15, tzinfo=UTC)  # 10:30:15 Pacific
CAL = QuotaCalendar()

GEMINI = ProviderLimits(
    provider="gemini",
    rpm=15,
    rpd=500,
    tpm=250_000,
    pool_daily_requests={"user_jobs": 100, "eval_dev": 350},
    reset_tz="America/Los_Angeles",
)
GROQ = ProviderLimits(
    provider="groq",
    rpm=30,
    rpd=1000,
    tpm=8_000,
    tpd=200_000,
    max_request_tokens=8_000,
    pool_daily_tokens={"user_jobs": 50_000, "eval_dev": 150_000},
)


def check(limits: ProviderLimits, usage: UsageSnapshot, est: int = 1000, purpose: str = "user"):
    return check_budget(limits, usage, est_tokens=est, purpose=purpose, now=NOW, calendar=CAL)  # type: ignore[arg-type]


def test_allows_when_under_every_limit() -> None:
    assert check(GEMINI, UsageSnapshot()).allowed


def test_demo_pool_exhausted_waits_until_pacific_midnight() -> None:
    d = check(GEMINI, UsageSnapshot(day_requests=100, pool_day_requests={"user_jobs": 100}))
    assert not d.allowed
    assert d.scope == "day"
    assert d.retry_at == datetime(2026, 12, 2, 8, 0, tzinfo=UTC)  # 00:00 PST


def test_eval_cannot_eat_demo_reservation() -> None:
    usage = UsageSnapshot(day_requests=350, pool_day_requests={"eval_dev": 350})
    assert not check(GEMINI, usage, purpose="eval").allowed
    assert check(GEMINI, usage, purpose="user").allowed


def test_rpm_stays_one_below_limit() -> None:
    assert check(GEMINI, UsageSnapshot(minute_requests=13)).allowed
    d = check(GEMINI, UsageSnapshot(minute_requests=14))
    assert not d.allowed
    assert d.scope == "minute"
    assert d.retry_at == datetime(2026, 12, 1, 18, 31, tzinfo=UTC)


def test_groq_per_request_cap_is_permanent_rejection() -> None:
    d = check(GROQ, UsageSnapshot(), est=8_001)
    assert not d.allowed
    assert d.scope == "request"
    assert d.retry_at is None


def test_groq_minute_tokens_include_this_request() -> None:
    assert check(GROQ, UsageSnapshot(minute_tokens=3_000), est=5_000).allowed
    assert not check(GROQ, UsageSnapshot(minute_tokens=3_001), est=5_000).allowed


def test_groq_daily_token_pools() -> None:
    usage = UsageSnapshot(day_tokens=149_500, pool_day_tokens={"eval_dev": 149_500})
    assert not check(GROQ, usage, est=1_000, purpose="eval").allowed
    assert check(GROQ, usage, est=1_000, purpose="user").allowed


def test_provider_block_wins_over_free_budget() -> None:
    until = datetime(2026, 12, 1, 19, 0, tzinfo=UTC)
    d = check(GEMINI, UsageSnapshot(blocked_until=until))
    assert not d.allowed
    assert d.scope == "blocked"
    assert d.retry_at == until


def test_expired_block_is_ignored() -> None:
    assert check(GEMINI, UsageSnapshot(blocked_until=datetime(2026, 12, 1, tzinfo=UTC))).allowed


def test_pacific_day_boundaries_across_dst_change() -> None:
    # 2027-03-14 is the US spring-forward day: next midnight is 07:00 UTC (PDT), not 08:00.
    before = datetime(2027, 3, 14, 12, 0, tzinfo=UTC)
    assert CAL.day_start(before, "America/Los_Angeles") == datetime(2027, 3, 14, 8, 0, tzinfo=UTC)
    assert CAL.next_day(before, "America/Los_Angeles") == datetime(2027, 3, 15, 7, 0, tzinfo=UTC)


def test_short_test_calendar_windows() -> None:
    cal = QuotaCalendar(day_seconds=10)
    t = datetime.fromtimestamp(1_000_003, UTC)
    assert cal.day_start(t, "UTC") == datetime.fromtimestamp(1_000_000, UTC)
    assert cal.next_day(t, "UTC") == datetime.fromtimestamp(1_000_010, UTC)
