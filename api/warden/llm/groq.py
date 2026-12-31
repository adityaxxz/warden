"""Groq via its OpenAI-compatible chat completions API."""

import json
from typing import Any, Unpack

from warden.llm.http_base import HttpLLMProvider, HttpProviderOptions, parse_duration_s
from warden.llm.jsonutil import num, obj, objs, text
from warden.llm.tokens import estimate_groq
from warden.llm.types import (
    LLMRequest,
    LLMResponse,
    ProviderError,
    ProviderName,
    RateLimited,
    RateLimitSnapshot,
    RequestTooLarge,
    ToolCall,
    Usage,
    is_transient_status,
)

ENDPOINT = "https://api.groq.com/openai/v1/chat/completions"


class GroqProvider(HttpLLMProvider):
    provider_name: ProviderName = "groq"

    def __init__(
        self,
        *,
        max_request_tokens: int = 8_000,
        reasoning_effort: str = "low",
        **kwargs: Unpack[HttpProviderOptions],
    ) -> None:
        super().__init__(**kwargs)
        self._max_request_tokens = max_request_tokens
        self._reasoning_effort = reasoning_effort

    def estimate_tokens(self, request: LLMRequest) -> int:
        return estimate_groq(request)

    def endpoint(self) -> str:
        return ENDPOINT

    def auth_headers(self) -> dict[str, str]:
        return {"Authorization": f"Bearer {self._api_key or ''}"}

    def generate(self, request: LLMRequest) -> LLMResponse:
        # The free plan rejects any request above its TPM cap outright: refuse before sending.
        est = self.estimate_tokens(request)
        if est > self._max_request_tokens:
            raise RequestTooLarge(
                f"groq request estimated at {est} tokens exceeds cap {self._max_request_tokens}"
            )
        return super().generate(request)

    def build_body(self, request: LLMRequest) -> dict[str, Any]:
        return {
            "model": self.model,
            "messages": chat_messages(request),
            "max_completion_tokens": request.max_output_tokens,
            "temperature": request.temperature,
            "reasoning_effort": self._reasoning_effort,
            **chat_tools(request),
        }

    def parse(self, status: int, body: dict[str, Any], headers: dict[str, str]) -> LLMResponse:
        message = text(obj(body.get("error")).get("message"))
        if status == 413:
            raise RequestTooLarge(f"groq HTTP 413: {message[:300]}")
        if status == 429:
            lowered = message.lower()
            scope = (
                "day"
                if ("per day" in lowered or "(rpd)" in lowered or "(tpd)" in lowered)
                else "minute"
            )
            retry = parse_duration_s(headers.get("retry-after")) or 60.0
            raise RateLimited("groq", scope, retry)
        if status != 200:
            raise ProviderError(
                f"groq HTTP {status}: {message[:300]}", transient=is_transient_status(status)
            )

        choices = objs(body.get("choices"))
        if not choices:
            raise ProviderError("groq returned no choices")
        msg = obj(choices[0].get("message"))
        return LLMResponse(
            provider="groq",
            model=self.model,
            text=text(msg.get("content")),
            tool_calls=chat_calls(msg),
            finish_reason=text(choices[0].get("finish_reason")) or None,
            usage=chat_usage(body),
            rate_limits=snapshot_from_headers(headers),
        )


def chat_messages(request: LLMRequest) -> list[dict[str, Any]]:
    """The conversation in the OpenAI chat format (Groq and OpenRouter)."""
    messages: list[dict[str, Any]] = []
    for m in request.messages:
        if m.role == "tool":
            messages.append(
                {"role": "tool", "tool_call_id": m.tool_call_id or "", "content": m.content}
            )
        elif m.role == "assistant" and m.tool_calls:
            messages.append(
                {
                    "role": "assistant",
                    "content": m.content or None,
                    "tool_calls": [
                        {
                            "id": tc.id,
                            "type": "function",
                            "function": {
                                "name": tc.name,
                                "arguments": json.dumps(tc.arguments, sort_keys=True),
                            },
                        }
                        for tc in m.tool_calls
                    ],
                }
            )
        else:
            messages.append({"role": m.role, "content": m.content})
    return messages


def chat_tools(request: LLMRequest) -> dict[str, Any]:
    if not request.tools:
        return {}
    return {
        "tools": [
            {
                "type": "function",
                "function": {
                    "name": t.name,
                    "description": t.description,
                    "parameters": t.parameters,
                },
            }
            for t in request.tools
        ]
    }


def chat_calls(message: dict[str, Any]) -> list[ToolCall]:
    calls: list[ToolCall] = []
    for tc in objs(message.get("tool_calls")):
        fn = obj(tc.get("function"))
        raw = text(fn.get("arguments")) or "{}"
        try:
            parsed: object = json.loads(raw)
        except json.JSONDecodeError:
            parsed = {"_raw": raw}
        args: dict[str, Any] = obj(parsed) or (
            {} if isinstance(parsed, dict) else {"_value": parsed}
        )
        calls.append(ToolCall(id=text(tc.get("id")), name=text(fn.get("name")), arguments=args))
    return calls


def chat_usage(body: dict[str, Any]) -> Usage:
    u = obj(body.get("usage"))
    return Usage(
        input_tokens=num(u.get("prompt_tokens")),
        output_tokens=num(u.get("completion_tokens")),
        cached_tokens=num(obj(u.get("prompt_tokens_details")).get("cached_tokens")),
        total_tokens=num(u.get("total_tokens")),
    )


def _int(v: str | None) -> int | None:
    try:
        return int(v) if v is not None else None
    except ValueError:
        return None


def snapshot_from_headers(h: dict[str, str]) -> RateLimitSnapshot | None:
    """Groq: *-requests headers describe the daily request quota, *-tokens the per-minute tokens."""
    if not any(k.startswith("x-ratelimit-") for k in h):
        return None
    return RateLimitSnapshot(
        limit_requests_day=_int(h.get("x-ratelimit-limit-requests")),
        remaining_requests_day=_int(h.get("x-ratelimit-remaining-requests")),
        reset_requests_s=parse_duration_s(h.get("x-ratelimit-reset-requests")),
        limit_tokens_minute=_int(h.get("x-ratelimit-limit-tokens")),
        remaining_tokens_minute=_int(h.get("x-ratelimit-remaining-tokens")),
        reset_tokens_s=parse_duration_s(h.get("x-ratelimit-reset-tokens")),
    )
