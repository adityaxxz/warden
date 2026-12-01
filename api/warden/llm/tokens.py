"""Token estimates made before a call is sent.

Groq: gpt-oss uses the o200k_harmony tokenizer, available locally through tiktoken, so the estimate
is close to exact. Gemini: no local tokenizer, so a conservative characters-per-token estimate is
padded by a margin. Both add a small per-message overhead for role and formatting tokens.
"""

import json
import logging
from functools import lru_cache
from typing import Protocol

import tiktoken

from warden.llm.types import LLMRequest

log = logging.getLogger(__name__)

PER_MESSAGE_OVERHEAD = 4
PER_TOOL_OVERHEAD = 8
# gpt-oss's Harmony chat template adds a built-in system preamble to every request. Measured at
# ~66 tokens in the 1.4 smoke test (93 real vs 27 counted); padded for safety.
GROQ_REQUEST_OVERHEAD = 80
# Conservative: English prose and code average roughly 3.5 to 4 characters per token.
CHARS_PER_TOKEN = 3.2


class _Encoder(Protocol):
    def encode(self, text: str, *, disallowed_special: tuple[()] = ()) -> list[int]: ...


@lru_cache
def _harmony() -> _Encoder | None:
    try:
        return tiktoken.get_encoding("o200k_harmony")
    except Exception:  # offline or tokenizer download failed: fall back to the heuristic
        log.warning("o200k_harmony tokenizer unavailable; using character heuristic")
        return None


def _request_text(request: LLMRequest) -> list[str]:
    parts: list[str] = []
    for m in request.messages:
        parts.append(m.content)
        for tc in m.tool_calls:
            parts.append(tc.name + json.dumps(tc.arguments, sort_keys=True))
    for t in request.tools:
        parts.append(t.name + t.description + json.dumps(t.parameters, sort_keys=True))
    return parts


def _overhead(request: LLMRequest) -> int:
    return PER_MESSAGE_OVERHEAD * len(request.messages) + PER_TOOL_OVERHEAD * len(request.tools)


def heuristic_input_tokens(request: LLMRequest) -> int:
    chars = sum(len(p) for p in _request_text(request))
    return int(chars / CHARS_PER_TOKEN) + 1 + _overhead(request)


def gpt_oss_input_tokens(request: LLMRequest) -> int:
    enc = _harmony()
    if enc is None:
        return heuristic_input_tokens(request)
    n = sum(len(enc.encode(p, disallowed_special=())) for p in _request_text(request))
    return n + _overhead(request)


def estimate_gemini(request: LLMRequest, margin: float) -> int:
    """Input estimate padded by `margin`, plus the max output tokens."""
    return int(heuristic_input_tokens(request) * (1 + margin)) + request.max_output_tokens


def estimate_groq(request: LLMRequest) -> int:
    """Input tokens plus max output tokens: Groq checks the whole request against its TPM cap."""
    return GROQ_REQUEST_OVERHEAD + gpt_oss_input_tokens(request) + request.max_output_tokens
