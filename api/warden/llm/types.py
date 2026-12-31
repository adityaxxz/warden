"""Provider-neutral request and response types for every LLM call."""

from typing import Any, Literal, Protocol

from pydantic import BaseModel, Field

ProviderName = Literal["gemini", "groq", "openrouter", "advisor", "fake"]
Purpose = Literal["user", "eval", "dev"]  # "user": jobs for signed-in users (D-32)
Role = Literal["system", "user", "assistant", "tool"]


class ToolCall(BaseModel):
    id: str
    name: str
    arguments: dict[str, Any] = Field(default_factory=dict)
    # Opaque provider data that must be echoed back on later turns
    # (e.g. Gemini 3 "thoughtSignature" on function calls).
    provider_meta: dict[str, Any] = Field(default_factory=dict)


class Message(BaseModel):
    role: Role
    content: str = ""
    tool_calls: list[ToolCall] = Field(default_factory=list[ToolCall])
    # For role="tool": which call this answers, and the tool's name.
    tool_call_id: str | None = None
    name: str | None = None


class ToolSpec(BaseModel):
    name: str
    description: str
    # JSON Schema for the arguments object.
    parameters: dict[str, Any] = Field(default_factory=lambda: {"type": "object", "properties": {}})


class LLMRequest(BaseModel):
    messages: list[Message]
    tools: list[ToolSpec] = Field(default_factory=list[ToolSpec])
    max_output_tokens: int = 1024
    temperature: float = 0.0


class Usage(BaseModel):
    input_tokens: int = 0
    output_tokens: int = 0  # includes reasoning/thinking tokens
    cached_tokens: int = 0
    total_tokens: int = 0


class RateLimitSnapshot(BaseModel):
    """What the provider's response headers said about remaining quota (Groq sends these)."""

    limit_requests_day: int | None = None
    remaining_requests_day: int | None = None
    reset_requests_s: float | None = None
    limit_tokens_minute: int | None = None
    remaining_tokens_minute: int | None = None
    reset_tokens_s: float | None = None


class LLMResponse(BaseModel):
    provider: ProviderName
    model: str
    text: str = ""
    tool_calls: list[ToolCall] = Field(default_factory=list[ToolCall])
    finish_reason: str | None = None
    usage: Usage = Field(default_factory=Usage)
    rate_limits: RateLimitSnapshot | None = None
    from_cassette: bool = False


class LLMProvider(Protocol):
    """A model endpoint. Implementations do one HTTP call and nothing else (no retries)."""

    @property
    def name(self) -> ProviderName: ...

    @property
    def model(self) -> str: ...

    def estimate_tokens(self, request: LLMRequest) -> int:
        """Upper-bound estimate of input tokens plus max output tokens for this request."""
        ...

    def generate(self, request: LLMRequest) -> LLMResponse: ...


class LLMError(Exception):
    """Base class for LLM layer errors."""


class RateLimited(LLMError):
    """The provider refused the call for quota reasons."""

    def __init__(
        self, provider: str, scope: Literal["minute", "day"], retry_after_s: float
    ) -> None:
        super().__init__(f"{provider} rate limited ({scope}); retry after {retry_after_s:.1f}s")
        self.provider = provider
        self.scope = scope
        self.retry_after_s = retry_after_s


class RequestTooLarge(LLMError):
    """Rejected locally: the estimated request exceeds a hard per-request cap."""


class ProviderError(LLMError):
    """Any other provider failure (HTTP error, malformed response).

    `transient` marks failures worth retrying unchanged: network errors, timeouts, HTTP 408/5xx.
    """

    def __init__(self, message: str, *, transient: bool = False) -> None:
        super().__init__(message)
        self.transient = transient


def is_transient_status(status: int) -> bool:
    return status == 408 or status >= 500


class CassetteMiss(LLMError):
    """Replay mode found no recorded response for this request."""
