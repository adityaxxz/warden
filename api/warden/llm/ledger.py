"""Budget ledger: counts requests and tokens per provider, purpose, minute and day.

`reserve` checks the rules in budget.py and, if allowed, books the estimated tokens immediately, so
two concurrent callers can never both take the last slot. `settle` swaps the estimate for the
real usage reported by the provider. Provider-signalled exhaustion (429s, rate-limit headers)
blocks the provider until the time the provider gave.
"""

from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any, Literal, Protocol, cast

from pydantic import BaseModel
from sqlalchemy import func, select, text, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from warden.db.models import LLMProviderState, LLMUsage
from warden.db.session import new_session
from warden.llm.budget import (
    POOL_OF,
    BudgetDecision,
    Pool,
    ProviderLimits,
    QuotaCalendar,
    UsageSnapshot,
    check_budget,
)
from warden.llm.types import Purpose, RateLimited, RateLimitSnapshot, Usage

Window = Literal["minute", "day"]


class Reservation(BaseModel):
    provider: str
    purpose: Purpose
    est_tokens: int
    minute_start: datetime
    day_start: datetime


def _now() -> datetime:
    return datetime.now(UTC)


class Ledger(Protocol):
    def reserve(
        self, provider: str, purpose: Purpose, est_tokens: int, now: datetime | None = None
    ) -> Reservation | BudgetDecision: ...

    def settle(self, reservation: Reservation, usage: Usage | None) -> None: ...

    def release(self, reservation: Reservation) -> None:
        """Give a booked call back to the day's budget: the provider refused it with a server
        error, so it used no quota. The minute window keeps it (it was sent)."""
        ...

    def observe_rate_limited(self, err: RateLimited, now: datetime | None = None) -> None: ...

    def observe_snapshot(
        self, provider: str, snap: RateLimitSnapshot, now: datetime | None = None
    ) -> None: ...

    def report(self, now: datetime | None = None) -> dict[str, Any]: ...


def _block_until(
    limits: ProviderLimits, calendar: QuotaCalendar, err: RateLimited, now: datetime
) -> datetime:
    until = now + timedelta(seconds=max(1.0, err.retry_after_s))
    if err.scope == "day":
        until = max(until, calendar.next_day(now, limits.reset_tz))
    return until


def _report_entry(
    limits: ProviderLimits, usage: UsageSnapshot, calendar: QuotaCalendar, now: datetime
) -> dict[str, Any]:
    pools: dict[str, Any] = {}
    for pool in ("user_jobs", "eval_dev"):
        p: Pool = pool
        entry: dict[str, Any] = {}
        if limits.pool_daily_requests is not None:
            cap = limits.pool_daily_requests.get(p, 0)
            used = usage.pool_day_requests.get(p, 0)
            entry["requests"] = {"used": used, "reserved": cap, "remaining": max(0, cap - used)}
        if limits.pool_daily_tokens is not None:
            cap = limits.pool_daily_tokens.get(p, 0)
            used = usage.pool_day_tokens.get(p, 0)
            entry["tokens"] = {"used": used, "reserved": cap, "remaining": max(0, cap - used)}
        if entry:
            pools[pool] = entry
    blocked = usage.blocked_until if usage.blocked_until and usage.blocked_until > now else None
    return {
        "day": {
            "requests": {"used": usage.day_requests, "limit": limits.rpd},
            "tokens": {"used": usage.day_tokens, "limit": limits.tpd},
            "resets_at": calendar.next_day(now, limits.reset_tz).isoformat(),
            "reset_timezone": limits.reset_tz,
        },
        "minute": {
            "requests": {"used": usage.minute_requests, "limit": limits.effective_rpm},
            "tokens": {"used": usage.minute_tokens, "limit": limits.tpm},
        },
        "pools": pools,
        "blocked_until": blocked.isoformat() if blocked else None,
    }


# --------------------------------------------------------------------------------------------
# In-memory ledger (unit tests, local experiments). Same rules, no persistence.
# --------------------------------------------------------------------------------------------


@dataclass
class _Counter:
    requests: int = 0
    tokens: int = 0


@dataclass
class InMemoryLedger:
    limits: dict[str, ProviderLimits]
    calendar: QuotaCalendar = field(default_factory=QuotaCalendar)
    counters: dict[tuple[str, str, Window, datetime], _Counter] = field(default_factory=lambda: {})
    blocked: dict[str, datetime] = field(default_factory=lambda: {})
    snapshots: dict[str, RateLimitSnapshot] = field(default_factory=lambda: {})

    def _usage(self, provider: str, now: datetime) -> UsageSnapshot:
        lim = self.limits[provider]
        m0 = self.calendar.minute_start(now)
        d0 = self.calendar.day_start(now, lim.reset_tz)
        mr = mt = dr = dt = 0
        pr: dict[Pool, int] = {}
        pt: dict[Pool, int] = {}
        for (prov, purpose, window, start), c in self.counters.items():
            if prov != provider:
                continue
            if window == "minute" and start == m0:
                mr += c.requests
                mt += c.tokens
            if window == "day" and start == d0:
                dr += c.requests
                dt += c.tokens
                pool = POOL_OF[purpose]  # type: ignore[index]
                pr[pool] = pr.get(pool, 0) + c.requests
                pt[pool] = pt.get(pool, 0) + c.tokens
        return UsageSnapshot(mr, mt, dr, dt, pr, pt, self.blocked.get(provider))

    def reserve(
        self, provider: str, purpose: Purpose, est_tokens: int, now: datetime | None = None
    ) -> Reservation | BudgetDecision:
        now = now or _now()
        lim = self.limits[provider]
        decision = check_budget(
            lim,
            self._usage(provider, now),
            est_tokens=est_tokens,
            purpose=purpose,
            now=now,
            calendar=self.calendar,
        )
        if not decision.allowed:
            return decision
        m0 = self.calendar.minute_start(now)
        d0 = self.calendar.day_start(now, lim.reset_tz)
        for window, start in (("minute", m0), ("day", d0)):
            c = self.counters.setdefault((provider, purpose, window, start), _Counter())  # type: ignore[arg-type]
            c.requests += 1
            c.tokens += est_tokens
        return Reservation(
            provider=provider, purpose=purpose, est_tokens=est_tokens, minute_start=m0, day_start=d0
        )

    def settle(self, reservation: Reservation, usage: Usage | None) -> None:
        if usage is None:
            return
        delta = usage.total_tokens - reservation.est_tokens
        for window, start in (("minute", reservation.minute_start), ("day", reservation.day_start)):
            key = (reservation.provider, reservation.purpose, window, start)
            if key in self.counters:  # pyright: ignore[reportUnnecessaryContains]
                self.counters[key].tokens += delta  # type: ignore[index]

    def release(self, reservation: Reservation) -> None:
        key = (reservation.provider, reservation.purpose, "day", reservation.day_start)
        c = self.counters.get(key)  # type: ignore[arg-type]
        if c is not None:
            c.requests = max(0, c.requests - 1)
            c.tokens = max(0, c.tokens - reservation.est_tokens)

    def observe_rate_limited(self, err: RateLimited, now: datetime | None = None) -> None:
        now = now or _now()
        self.blocked[err.provider] = _block_until(
            self.limits[err.provider], self.calendar, err, now
        )

    def observe_snapshot(
        self, provider: str, snap: RateLimitSnapshot, now: datetime | None = None
    ) -> None:
        now = now or _now()
        self.snapshots[provider] = snap
        if snap.remaining_requests_day == 0 and snap.reset_requests_s is not None:
            self.blocked[provider] = now + timedelta(seconds=snap.reset_requests_s)

    def report(self, now: datetime | None = None) -> dict[str, Any]:
        now = now or _now()
        return {
            p: _report_entry(lim, self._usage(p, now), self.calendar, now)
            for p, lim in self.limits.items()
            if p != "fake"
        }


# --------------------------------------------------------------------------------------------
# Postgres ledger (production). A per-provider advisory lock serializes check-and-book.
# --------------------------------------------------------------------------------------------


@dataclass
class PostgresLedger:
    limits: dict[str, ProviderLimits]
    calendar: QuotaCalendar = field(default_factory=QuotaCalendar)

    def _usage(self, s: Session, provider: str, now: datetime) -> UsageSnapshot:
        lim = self.limits[provider]
        m0 = self.calendar.minute_start(now)
        d0 = self.calendar.day_start(now, lim.reset_tz)
        rows = s.execute(
            select(
                LLMUsage.purpose,
                LLMUsage.window_kind,
                func.sum(LLMUsage.requests),
                func.sum(LLMUsage.tokens),
            )
            .where(
                LLMUsage.provider == provider,
                ((LLMUsage.window_kind == "minute") & (LLMUsage.window_start == m0))
                | ((LLMUsage.window_kind == "day") & (LLMUsage.window_start == d0)),
            )
            .group_by(LLMUsage.purpose, LLMUsage.window_kind)
        ).all()
        mr = mt = dr = dt = 0
        pr: dict[Pool, int] = {}
        pt: dict[Pool, int] = {}
        for purpose, window, req, tok in rows:
            req_i, tok_i = int(req or 0), int(tok or 0)
            if window == "minute":
                mr += req_i
                mt += tok_i
            else:
                dr += req_i
                dt += tok_i
                pool: Pool = POOL_OF[cast(Purpose, purpose)]
                pr[pool] = pr.get(pool, 0) + req_i
                pt[pool] = pt.get(pool, 0) + tok_i
        state = s.get(LLMProviderState, provider)
        blocked = state.blocked_until if state is not None else None
        return UsageSnapshot(mr, mt, dr, dt, pr, pt, blocked)

    def reserve(
        self, provider: str, purpose: Purpose, est_tokens: int, now: datetime | None = None
    ) -> Reservation | BudgetDecision:
        now = now or _now()
        lim = self.limits[provider]
        with new_session() as s, s.begin():
            s.execute(text("SELECT pg_advisory_xact_lock(hashtext(:k))"), {"k": f"llm:{provider}"})
            decision = check_budget(
                lim,
                self._usage(s, provider, now),
                est_tokens=est_tokens,
                purpose=purpose,
                now=now,
                calendar=self.calendar,
            )
            if not decision.allowed:
                return decision
            m0 = self.calendar.minute_start(now)
            d0 = self.calendar.day_start(now, lim.reset_tz)
            for window, start in (("minute", m0), ("day", d0)):
                stmt = insert(LLMUsage).values(
                    provider=provider,
                    purpose=purpose,
                    window_kind=window,
                    window_start=start,
                    requests=1,
                    tokens=est_tokens,
                )
                s.execute(
                    stmt.on_conflict_do_update(
                        index_elements=["provider", "purpose", "window_kind", "window_start"],
                        set_={
                            "requests": LLMUsage.requests + 1,
                            "tokens": LLMUsage.tokens + est_tokens,
                        },
                    )
                )
        return Reservation(
            provider=provider, purpose=purpose, est_tokens=est_tokens, minute_start=m0, day_start=d0
        )

    def settle(self, reservation: Reservation, usage: Usage | None) -> None:
        if usage is None:
            return
        delta = usage.total_tokens - reservation.est_tokens
        with new_session() as s, s.begin():
            for window, start in (
                ("minute", reservation.minute_start),
                ("day", reservation.day_start),
            ):
                s.execute(
                    update(LLMUsage)
                    .where(
                        LLMUsage.provider == reservation.provider,
                        LLMUsage.purpose == reservation.purpose,
                        LLMUsage.window_kind == window,
                        LLMUsage.window_start == start,
                    )
                    .values(
                        tokens=LLMUsage.tokens + delta,
                        input_tokens=LLMUsage.input_tokens + usage.input_tokens,
                        output_tokens=LLMUsage.output_tokens + usage.output_tokens,
                    )
                )

    def release(self, reservation: Reservation) -> None:
        with new_session() as s, s.begin():
            s.execute(
                update(LLMUsage)
                .where(
                    LLMUsage.provider == reservation.provider,
                    LLMUsage.purpose == reservation.purpose,
                    LLMUsage.window_kind == "day",
                    LLMUsage.window_start == reservation.day_start,
                )
                .values(
                    requests=func.greatest(LLMUsage.requests - 1, 0),
                    tokens=func.greatest(LLMUsage.tokens - reservation.est_tokens, 0),
                )
            )

    def _set_state(
        self,
        provider: str,
        *,
        blocked_until: datetime | None = None,
        snapshot: dict[str, Any] | None = None,
    ) -> None:
        values: dict[str, Any] = {"provider": provider, "updated_at": _now()}
        update: dict[str, Any] = {"updated_at": _now()}
        if blocked_until is not None:
            values["blocked_until"] = blocked_until
            update["blocked_until"] = func.greatest(
                func.coalesce(LLMProviderState.blocked_until, blocked_until), blocked_until
            )
        if snapshot is not None:
            values["last_rate_limits"] = snapshot
            update["last_rate_limits"] = snapshot
        with new_session() as s, s.begin():
            s.execute(
                insert(LLMProviderState)
                .values(**values)
                .on_conflict_do_update(index_elements=["provider"], set_=update)
            )

    def observe_rate_limited(self, err: RateLimited, now: datetime | None = None) -> None:
        now = now or _now()
        until = _block_until(self.limits[err.provider], self.calendar, err, now)
        self._set_state(err.provider, blocked_until=until)

    def observe_snapshot(
        self, provider: str, snap: RateLimitSnapshot, now: datetime | None = None
    ) -> None:
        now = now or _now()
        blocked = None
        if snap.remaining_requests_day == 0 and snap.reset_requests_s is not None:
            blocked = now + timedelta(seconds=snap.reset_requests_s)
        self._set_state(provider, blocked_until=blocked, snapshot=snap.model_dump())

    def report(self, now: datetime | None = None) -> dict[str, Any]:
        now = now or _now()
        out: dict[str, Any] = {}
        with new_session() as s:
            for p, lim in self.limits.items():
                if p == "fake":
                    continue
                out[p] = _report_entry(lim, self._usage(s, p, now), self.calendar, now)
                state = s.get(LLMProviderState, p)
                out[p]["last_rate_limit_headers"] = state.last_rate_limits if state else None
        return out
