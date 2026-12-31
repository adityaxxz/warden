"""OpenRouter's free models (D-66), through its OpenAI-compatible chat completions API.

Only for comparing it with Gemini, which stays Warden's model: the same upgrade on both tells a
limit of the model from a limit of the agent around it. Off unless UPGRADE_PROVIDER says so.
Only model names ending in ":free" are accepted (config): the same name without it is billed.
"""

from typing import Any, Unpack

from warden.llm.groq import chat_calls, chat_messages, chat_tools, chat_usage
from warden.llm.http_base import HttpLLMProvider, HttpProviderOptions, parse_duration_s
from warden.llm.jsonutil import num, obj, objs, text
from warden.llm.tokens import estimate_gemini
from warden.llm.types import (
    LLMRequest,
    LLMResponse,
    ProviderError,
    ProviderName,
    RateLimited,
    is_transient_status,
)

ENDPOINT = "https://openrouter.ai/api/v1/chat/completions"
# These models think between tool calls and work better when they see that thinking again. The
# latest turns are enough, and all of it would soon be larger than the rest of the request.
REASONING_TURNS = 3
_REASONING = "reasoning_details"


class OpenRouterProvider(HttpLLMProvider):
    provider_name: ProviderName = "openrouter"

    def __init__(
        self,
        *,
        estimate_margin: float = 0.15,
        max_output_tokens: int = 16_000,
        reasoning_effort: str = "high",
        **kwargs: Unpack[HttpProviderOptions],
    ) -> None:
        super().__init__(**kwargs)
        self._margin = estimate_margin
        self._max_output_tokens = max_output_tokens
        self._reasoning_effort = reasoning_effort

    def estimate_tokens(self, request: LLMRequest) -> int:
        return estimate_gemini(request, self._margin)

    def endpoint(self) -> str:
        return ENDPOINT

    def auth_headers(self) -> dict[str, str]:
        return {"Authorization": f"Bearer {self._api_key or ''}"}

    def build_body(self, request: LLMRequest) -> dict[str, Any]:
        messages = chat_messages(request)
        thinking = [
            (sent, m.tool_calls[0].provider_meta[_REASONING])
            for sent, m in zip(messages, request.messages, strict=True)
            if m.tool_calls and _REASONING in m.tool_calls[0].provider_meta
        ]
        for sent, details in thinking[-REASONING_TURNS:]:
            sent[_REASONING] = details
        return {
            "model": self.model,
            "messages": messages,
            "max_tokens": max(request.max_output_tokens, self._max_output_tokens),
            "temperature": request.temperature,
            "reasoning": {"effort": self._reasoning_effort},
            **chat_tools(request),
        }

    def parse(self, status: int, body: dict[str, Any], headers: dict[str, str]) -> LLMResponse:
        choices = objs(body.get("choices"))
        # An error while the model was already answering arrives with HTTP 200, in the body.
        error = obj(body.get("error")) or (obj(choices[0].get("error")) if choices else {})
        if status == 200 and error:
            status = num(error.get("code")) or 502
        message = text(error.get("message"))
        if status == 429:
            day = "per-day" in message or "per day" in message
            retry = parse_duration_s(headers.get("retry-after")) or 60.0
            raise RateLimited("openrouter", "day" if day else "minute", retry)
        if status != 200:
            raise ProviderError(
                f"openrouter HTTP {status}: {message[:300]}", transient=is_transient_status(status)
            )
        if not choices:
            raise ProviderError("openrouter returned no choices", transient=True)
        msg = obj(choices[0].get("message"))
        calls = chat_calls(msg)
        details = msg.get(_REASONING)
        if calls and details:
            calls[0].provider_meta[_REASONING] = details
        return LLMResponse(
            provider="openrouter",
            model=self.model,
            text=text(msg.get("content")),
            tool_calls=calls,
            finish_reason=text(choices[0].get("finish_reason")) or None,
            usage=chat_usage(body),
        )
