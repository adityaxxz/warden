"""FakeLLM: scripted responses for tests, CI and chaos runs. Never touches the network."""

from collections.abc import Callable, Sequence

from warden.llm.tokens import heuristic_input_tokens
from warden.llm.types import (
    LLMError,
    LLMRequest,
    LLMResponse,
    ProviderName,
    ToolCall,
    Usage,
)

Script = Sequence[LLMResponse | LLMError | str] | Callable[[LLMRequest, int], LLMResponse]


class FakeLLM:
    """Returns scripted responses in order (or from a callable). Strings become text replies.

    Scripted LLMError instances are raised, which lets tests simulate rate limits and failures.
    `name` can impersonate a real provider so router tests exercise real routing paths.
    """

    def __init__(
        self,
        script: Script = (),
        *,
        name: ProviderName = "fake",
        model: str = "fake-model",
        max_request_tokens: int | None = None,
    ) -> None:
        self._script = script
        self._name: ProviderName = name
        self._model = model
        self.max_request_tokens = max_request_tokens
        self.requests: list[LLMRequest] = []

    @property
    def name(self) -> ProviderName:
        return self._name

    @property
    def model(self) -> str:
        return self._model

    def estimate_tokens(self, request: LLMRequest) -> int:
        return heuristic_input_tokens(request) + request.max_output_tokens

    def generate(self, request: LLMRequest) -> LLMResponse:
        index = len(self.requests)
        self.requests.append(request)
        if callable(self._script):
            return self._script(request, index)
        if index >= len(self._script):
            raise LLMError(f"FakeLLM script exhausted after {index} calls")
        item = self._script[index]
        if isinstance(item, LLMError):
            raise item
        if isinstance(item, str):
            item = LLMResponse(provider=self._name, model=self._model, text=item)
        if item.usage.total_tokens == 0:
            used_in = heuristic_input_tokens(request)
            used_out = max(1, len(item.text) // 4)
            item = item.model_copy(
                update={
                    "usage": Usage(
                        input_tokens=used_in,
                        output_tokens=used_out,
                        total_tokens=used_in + used_out,
                    )
                }
            )
        return item


def tool_reply(name: str, call_id: str = "call_0", **arguments: object) -> LLMResponse:
    """Helper: a scripted response that asks for one tool call."""
    return LLMResponse(
        provider="fake",
        model="fake-model",
        tool_calls=[ToolCall(id=call_id, name=name, arguments=dict(arguments))],
    )
