"""OpenRouter's free models (D-66): the request, the answers and the refusals, without a network."""

import json
from typing import Any

import httpx
import pytest
from pydantic import ValidationError

from warden.config import Settings
from warden.llm.budget import limits_from_settings
from warden.llm.openrouter import REASONING_TURNS, OpenRouterProvider
from warden.llm.types import LLMRequest, Message, ProviderError, RateLimited, ToolCall, ToolSpec


def _provider(status: int, body: dict[str, Any], sent: list[dict[str, Any]]) -> OpenRouterProvider:
    def answer(request: httpx.Request) -> httpx.Response:
        sent.append(json.loads(request.content))
        assert request.headers["Authorization"] == "Bearer k"
        return httpx.Response(status, json=body)

    client = httpx.Client(transport=httpx.MockTransport(answer))
    return OpenRouterProvider(api_key="k", model="z-ai/glm-5.3:free", client=client)


def _call(n: int, thought: str | None = None) -> Message:
    meta = {"reasoning_details": [{"text": thought}]} if thought else {}
    call = ToolCall(id=f"c{n}", name="read_file", arguments={"path": "a"}, provider_meta=meta)
    return Message(role="assistant", tool_calls=[call])


REQUEST = LLMRequest(
    messages=[Message(role="user", content="hi")],
    tools=[ToolSpec(name="read_file", description="d")],
    max_output_tokens=1_024,
)
OK: dict[str, Any] = {
    "choices": [
        {
            "finish_reason": "tool_calls",
            "message": {
                "content": None,
                "reasoning_details": [{"text": "hm"}],
                "tool_calls": [
                    {"id": "c1", "function": {"name": "read_file", "arguments": '{"path": "a"}'}}
                ],
            },
        }
    ],
    "usage": {"prompt_tokens": 10, "completion_tokens": 5, "total_tokens": 15},
}


def test_a_tool_call_comes_back_with_its_thinking() -> None:
    sent: list[dict[str, Any]] = []
    out = _provider(200, OK, sent).generate(REQUEST)
    assert out.tool_calls[0].arguments == {"path": "a"} and out.usage.total_tokens == 15
    assert out.tool_calls[0].provider_meta == {"reasoning_details": [{"text": "hm"}]}
    assert sent[0]["max_tokens"] == 16_000  # room to think, on top of the short answer
    assert sent[0]["tools"][0]["function"]["name"] == "read_file"


def test_only_the_latest_thinking_is_sent_back() -> None:
    sent: list[dict[str, Any]] = []
    history = [_call(n, f"t{n}") for n in range(REASONING_TURNS + 2)]
    request = REQUEST.model_copy(update={"messages": [*REQUEST.messages, *history]})
    _provider(200, OK, sent).generate(request)
    with_thinking = [
        m["reasoning_details"][0]["text"]
        for m in sent[0]["messages"][1:]
        if "reasoning_details" in m
    ]
    assert with_thinking == ["t2", "t3", "t4"]


@pytest.mark.parametrize(
    ("message", "scope"),
    [
        ("Rate limit exceeded: free-models-per-day. Add 10 credits", "day"),
        ("Rate limit exceeded: free-models-per-min.", "minute"),
        ("z-ai/glm-5.3:free is temporarily rate-limited upstream", "minute"),
    ],
)
def test_a_refusal_says_how_long_to_wait(message: str, scope: str) -> None:
    provider = _provider(429, {"error": {"code": 429, "message": message}}, [])
    with pytest.raises(RateLimited) as e:
        provider.generate(REQUEST)
    assert e.value.scope == scope


def test_an_error_inside_a_200_answer_is_an_error() -> None:
    late = {"choices": [{"error": {"code": 502, "message": "provider died"}, "message": {}}]}
    with pytest.raises(ProviderError) as e:
        _provider(200, late, []).generate(REQUEST)
    assert e.value.transient
    with pytest.raises(ProviderError) as no_key:
        _provider(401, {"error": {"code": 401, "message": "no"}}, []).generate(REQUEST)
    assert not no_key.value.transient


def test_only_free_models_can_be_configured(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("OPENROUTER_MODEL", "z-ai/glm-5.3")
    with pytest.raises(ValidationError):
        Settings()
    monkeypatch.setenv("OPENROUTER_MODEL", "nvidia/nemotron-3-ultra-550b-a55b:free")
    s = Settings()
    assert s.upgrade_provider == "gemini"  # Warden's model unless a comparison is switched on
    assert limits_from_settings(s)["openrouter"].rpd == 50
