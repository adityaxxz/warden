"""LLMRouter: decides which provider serves a call right now, or until when the caller must wait.

Policies:
- pinned_model: exactly one provider (evals). Never falls back, so one eval condition never mixes
  models.
- prefer_gemini_with_groq_fallback: Gemini first; Groq only if the request is estimated under the
  fallback cap (D-15) and only for non-eval purposes.

The router never sleeps. It returns a RouteWait and the durable workflow does the waiting.
"""

from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime
from typing import Literal

from warden.llm.budget import BudgetDecision
from warden.llm.ledger import Ledger, Reservation
from warden.llm.types import LLMProvider, LLMRequest, ProviderName, Purpose, RequestTooLarge

Policy = Literal["pinned_model", "prefer_gemini_with_groq_fallback"]


@dataclass(frozen=True)
class RouteChoice:
    provider: ProviderName
    reservation: Reservation
    est_tokens: int


@dataclass(frozen=True)
class RouteWait:
    until: datetime
    reason: str


class LLMRouter:
    def __init__(
        self,
        providers: Mapping[str, LLMProvider],
        ledger: Ledger,
        *,
        groq_fallback_max_tokens: int = 7_000,
    ) -> None:
        self.providers = providers
        self.ledger = ledger
        self.groq_fallback_max_tokens = groq_fallback_max_tokens

    def candidates(
        self, policy: Policy, purpose: Purpose, pinned: ProviderName | None
    ) -> list[ProviderName]:
        if policy == "pinned_model":
            if pinned is None:
                raise ValueError("pinned_model policy needs a pinned provider")
            return [pinned]
        if purpose == "eval":
            raise ValueError("evals must use pinned_model: never mix models inside one condition")
        return ["gemini", "groq"]

    def plan(
        self,
        request: LLMRequest,
        *,
        purpose: Purpose,
        policy: Policy,
        pinned: ProviderName | None = None,
        max_context_tokens: int | None = None,
        now: datetime | None = None,
    ) -> RouteChoice | RouteWait:
        names = self.candidates(policy, purpose, pinned)
        primary = names[0]
        waits: list[BudgetDecision] = []
        rejections: list[str] = []

        for name in names:
            provider = self.providers.get(name)
            if provider is None:
                rejections.append(f"{name}: not configured")
                continue
            est = provider.estimate_tokens(request)
            if max_context_tokens is not None and est > max_context_tokens:
                rejections.append(
                    f"{name}: ~{est} tokens exceeds context budget {max_context_tokens}"
                )
                continue
            if name == "groq" and name != primary and est > self.groq_fallback_max_tokens:
                rejections.append(
                    f"groq fallback: ~{est} tokens exceeds {self.groq_fallback_max_tokens}"
                )
                continue
            result = self.ledger.reserve(name, purpose, est, now)
            if isinstance(result, Reservation):
                return RouteChoice(provider=name, reservation=result, est_tokens=est)
            if result.retry_at is None:
                rejections.append(f"{name}: {result.reason}")
            else:
                waits.append(result)

        if waits:
            timed = [(d.retry_at, d.reason) for d in waits if d.retry_at is not None]
            until, reason = min(timed, key=lambda t: t[0])
            return RouteWait(until=until, reason=reason)
        raise RequestTooLarge("; ".join(rejections) or "no provider can serve this request")
