"""Gemini via the Generative Language REST API (v1beta generateContent)."""

import json
from typing import Any, Unpack

from warden.llm.http_base import HttpLLMProvider, HttpProviderOptions, parse_duration_s
from warden.llm.jsonutil import num, obj, objs, text
from warden.llm.tokens import estimate_gemini
from warden.llm.types import (
    LLMRequest,
    LLMResponse,
    ProviderError,
    ProviderName,
    RateLimited,
    ToolCall,
    Usage,
    is_transient_status,
)

BASE_URL = "https://generativelanguage.googleapis.com/v1beta"


class GeminiProvider(HttpLLMProvider):
    provider_name: ProviderName = "gemini"

    def __init__(
        self, *, estimate_margin: float = 0.15, **kwargs: Unpack[HttpProviderOptions]
    ) -> None:
        super().__init__(**kwargs)
        self._margin = estimate_margin

    def estimate_tokens(self, request: LLMRequest) -> int:
        return estimate_gemini(request, self._margin)

    def endpoint(self) -> str:
        return f"{BASE_URL}/models/{self.model}:generateContent"

    def auth_headers(self) -> dict[str, str]:
        return {"x-goog-api-key": self._api_key or ""}

    def build_body(self, request: LLMRequest) -> dict[str, Any]:
        system = [m.content for m in request.messages if m.role == "system" and m.content]
        contents: list[dict[str, Any]] = []
        for m in request.messages:
            if m.role == "system":
                continue
            role = "model" if m.role == "assistant" else "user"
            parts: list[dict[str, Any]] = []
            if m.role == "tool":
                parts.append(
                    {
                        "functionResponse": {
                            "name": m.name or "tool",
                            "response": {"result": m.content},
                        }
                    }
                )
            else:
                if m.content:
                    parts.append({"text": m.content})
                for tc in m.tool_calls:
                    parts.append(
                        {
                            "functionCall": {"name": tc.name, "args": tc.arguments},
                            **tc.provider_meta,
                        }
                    )
            if role == "model":
                _sign_foreign_calls(parts)
            # Gemini wants alternating turns: merge consecutive same-role messages.
            if contents and contents[-1]["role"] == role:
                contents[-1]["parts"].extend(parts)
            else:
                contents.append({"role": role, "parts": parts})

        body: dict[str, Any] = {
            "contents": contents,
            "generationConfig": {
                "maxOutputTokens": request.max_output_tokens,
                "temperature": request.temperature,
            },
        }
        if system:
            body["systemInstruction"] = {"parts": [{"text": "\n\n".join(system)}]}
        if request.tools:
            body["tools"] = [
                {
                    "functionDeclarations": [
                        {"name": t.name, "description": t.description, "parameters": t.parameters}
                        for t in request.tools
                    ]
                }
            ]
        return body

    def parse(self, status: int, body: dict[str, Any], headers: dict[str, str]) -> LLMResponse:
        if status == 429:
            raise _rate_limited(body)
        if status != 200:
            msg = text(obj(body.get("error")).get("message"))
            raise ProviderError(
                f"gemini HTTP {status}: {msg[:300]}", transient=is_transient_status(status)
            )

        candidates = objs(body.get("candidates"))
        if not candidates:
            raise ProviderError(f"gemini returned no candidates: {body.get('promptFeedback')}")
        cand = candidates[0]
        texts: list[str] = []
        calls: list[ToolCall] = []
        for i, part in enumerate(objs(obj(cand.get("content")).get("parts"))):
            if part.get("thought"):
                continue
            if "text" in part:
                texts.append(text(part["text"]))
            fc = obj(part.get("functionCall"))
            if fc:
                meta = {k: v for k, v in part.items() if k == "thoughtSignature"}
                calls.append(
                    ToolCall(
                        id=text(fc.get("id")) or f"call_{i}",
                        name=text(fc.get("name")),
                        arguments=obj(fc.get("args")),
                        provider_meta=meta,
                    )
                )
        um = obj(body.get("usageMetadata"))
        input_tokens = num(um.get("promptTokenCount"))
        output_tokens = num(um.get("candidatesTokenCount")) + num(um.get("thoughtsTokenCount"))
        return LLMResponse(
            provider="gemini",
            model=self.model,
            text="".join(texts),
            tool_calls=calls,
            finish_reason=text(cand.get("finishReason")) or None,
            usage=Usage(
                input_tokens=input_tokens,
                output_tokens=output_tokens,
                cached_tokens=num(um.get("cachedContentTokenCount")),
                total_tokens=num(um.get("totalTokenCount"), input_tokens + output_tokens),
            ),
        )


def _rate_limited(body: dict[str, Any]) -> RateLimited:
    """Gemini 429s carry QuotaFailure (which quota) and RetryInfo (how long) in error.details."""
    is_day = False
    retry_s = 60.0
    for d in objs(obj(body.get("error")).get("details")):
        kind = text(d.get("@type"))
        if kind.endswith("QuotaFailure") and "PerDay" in json.dumps(d.get("violations", [])):
            is_day = True
        elif kind.endswith("RetryInfo"):
            parsed = parse_duration_s(text(d.get("retryDelay")))
            if parsed is not None:
                retry_s = parsed
    return RateLimited("gemini", "day" if is_day else "minute", retry_s)


class AdvisorProvider(GeminiProvider):
    """The same Gemini API under its own name (D-28): its own ledger row, queue and cassettes."""

    provider_name: ProviderName = "advisor"


# Gemini 3 rejects a request whose history holds a function call without a thought signature
# (HTTP 400). Calls made by another model (a Groq fallback turn, D-15) or written by Warden have
# none, so the first call of such a turn gets the placeholder Google documents for this case.
FOREIGN_CALL_SIGNATURE = "skip_thought_signature_validator"


def _sign_foreign_calls(parts: list[dict[str, Any]]) -> None:
    calls = [p for p in parts if "functionCall" in p]
    if calls and not any("thoughtSignature" in p for p in calls):
        calls[0]["thoughtSignature"] = FOREIGN_CALL_SIGNATURE
