"""Wiring: builds the router (providers, ledger, cassettes) from settings, once per process.

Durable steps look the router up here, so tests can swap in FakeLLM and an in-memory ledger with
`set_router`.
"""

from pathlib import Path

from warden.config import Settings, get_settings
from warden.llm.budget import limits_from_settings
from warden.llm.cassettes import CassetteStore
from warden.llm.gemini import AdvisorProvider, GeminiProvider
from warden.llm.groq import GroqProvider
from warden.llm.http_base import HttpProviderOptions
from warden.llm.ledger import PostgresLedger
from warden.llm.openrouter import OpenRouterProvider
from warden.llm.router import LLMRouter
from warden.llm.types import LLMProvider

_router: LLMRouter | None = None


def build_router(settings: Settings) -> LLMRouter:
    store = CassetteStore(Path(settings.cassette_dir))
    common: HttpProviderOptions = {
        "api_key": None,
        "model": "",
        "timeout_s": settings.llm_http_timeout_s,
        "cassettes": store,
        "cassette_mode": settings.llm_cassette_mode,
    }
    providers: dict[str, LLMProvider] = {
        "gemini": GeminiProvider(
            estimate_margin=settings.gemini_estimate_margin,
            extra_keys=[settings.gemini_api_key_2] if settings.gemini_api_key_2 else [],
            reset_tz=settings.gemini_reset_tz,
            **{**common, "api_key": settings.gemini_api_key, "model": settings.gemini_model},
        ),
        "groq": GroqProvider(
            max_request_tokens=settings.groq_tpm,
            reasoning_effort=settings.groq_reasoning_effort,
            **{**common, "api_key": settings.groq_api_key, "model": settings.groq_model},
        ),
    }
    if settings.openrouter_api_key:  # D-66
        providers["openrouter"] = OpenRouterProvider(
            estimate_margin=settings.gemini_estimate_margin,
            max_output_tokens=settings.openrouter_max_output_tokens,
            reasoning_effort=settings.openrouter_reasoning_effort,
            **{
                **common,
                "api_key": settings.openrouter_api_key,
                "model": settings.openrouter_model,
                "timeout_s": settings.openrouter_timeout_s,
            },
        )
    if settings.advisor_model:  # D-28, off unless configured
        providers["advisor"] = AdvisorProvider(
            estimate_margin=settings.gemini_estimate_margin,
            **{
                **common,
                "api_key": settings.gemini_api_key,
                "model": settings.advisor_model,
                "timeout_s": settings.advisor_timeout_s,
            },
        )
    return LLMRouter(
        providers,
        PostgresLedger(limits_from_settings(settings)),
        groq_fallback_max_tokens=settings.groq_fallback_max_tokens,
    )


def get_router() -> LLMRouter:
    global _router
    if _router is None:
        _router = build_router(get_settings())
    return _router


def set_router(router: LLMRouter | None) -> None:
    global _router
    _router = router
