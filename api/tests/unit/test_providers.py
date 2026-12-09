"""Provider request building and response parsing, with HTTP mocked (never the real network)."""

import json
from pathlib import Path
from typing import Any

import httpx
import pytest

from warden.llm.cassettes import CassetteStore
from warden.llm.gemini import GeminiProvider
from warden.llm.groq import GroqProvider, snapshot_from_headers
from warden.llm.http_base import parse_duration_s
from warden.llm.types import (
    CassetteMiss,
    LLMRequest,
    Message,
    ProviderError,
    RateLimited,
    RequestTooLarge,
    ToolCall,
    ToolSpec,
)


def client(
    status: int, body: dict[str, Any], headers: dict[str, str] | None = None
) -> httpx.Client:
    calls: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request)
        return httpx.Response(status, json=body, headers=headers or {})

    c = httpx.Client(transport=httpx.MockTransport(handler))
    c.calls = calls  # type: ignore[attr-defined]
    return c


def exploding_client() -> httpx.Client:
    def handler(request: httpx.Request) -> httpx.Response:
        raise AssertionError("network must not be called")

    return httpx.Client(transport=httpx.MockTransport(handler))


def simple_request(**kw: Any) -> LLMRequest:
    return LLMRequest(
        messages=[Message(role="system", content="rules"), Message(role="user", content="hi")], **kw
    )


GROQ_OK = {
    "choices": [{"message": {"content": "hello"}, "finish_reason": "stop"}],
    "usage": {"prompt_tokens": 20, "completion_tokens": 5, "total_tokens": 25},
}
GEMINI_OK = {
    "candidates": [
        {
            "content": {
                "parts": [
                    {"text": "thinking", "thought": True},
                    {"text": "hello"},
                    {
                        "functionCall": {"name": "read_file", "args": {"path": "a.ts"}},
                        "thoughtSignature": "sig123",
                    },
                ]
            },
            "finishReason": "STOP",
        }
    ],
    "usageMetadata": {
        "promptTokenCount": 30,
        "candidatesTokenCount": 7,
        "thoughtsTokenCount": 3,
        "totalTokenCount": 40,
    },
}


def test_groq_rejects_oversized_request_before_any_http() -> None:
    p = GroqProvider(api_key="k", model="m", max_request_tokens=8_000, client=exploding_client())
    big = LLMRequest(
        messages=[Message(role="user", content="word " * 9_000)], max_output_tokens=100
    )
    with pytest.raises(RequestTooLarge):
        p.generate(big)


def test_groq_body_and_parse() -> None:
    c = client(
        200,
        GROQ_OK,
        {"x-ratelimit-remaining-requests": "999", "x-ratelimit-reset-requests": "1m26.4s"},
    )
    p = GroqProvider(api_key="k", model="openai/gpt-oss-120b", reasoning_effort="low", client=c)
    resp = p.generate(simple_request(max_output_tokens=64))
    sent = json.loads(c.calls[0].content)  # type: ignore[attr-defined]
    assert sent["reasoning_effort"] == "low"
    assert sent["max_completion_tokens"] == 64
    assert sent["messages"][0] == {"role": "system", "content": "rules"}
    assert c.calls[0].headers["authorization"] == "Bearer k"  # type: ignore[attr-defined]
    assert resp.text == "hello"
    assert resp.usage.total_tokens == 25
    assert resp.rate_limits is not None
    assert resp.rate_limits.remaining_requests_day == 999
    assert resp.rate_limits.reset_requests_s == pytest.approx(86.4)


def test_groq_tool_round_trip_shape() -> None:
    c = client(200, GROQ_OK)
    p = GroqProvider(api_key="k", model="m", client=c)
    req = LLMRequest(
        messages=[
            Message(role="user", content="fix it"),
            Message(
                role="assistant",
                tool_calls=[ToolCall(id="c1", name="read_file", arguments={"path": "a"})],
            ),
            Message(role="tool", tool_call_id="c1", name="read_file", content="contents"),
        ],
        tools=[ToolSpec(name="read_file", description="read")],
    )
    p.generate(req)
    sent = json.loads(c.calls[0].content)  # type: ignore[attr-defined]
    assert sent["messages"][1]["tool_calls"][0]["function"]["arguments"] == '{"path": "a"}'
    assert sent["messages"][2] == {"role": "tool", "tool_call_id": "c1", "content": "contents"}
    assert sent["tools"][0]["type"] == "function"


@pytest.mark.parametrize(
    ("message", "scope"),
    [
        ("Rate limit reached on tokens per day (TPD): Limit 200000", "day"),
        ("Rate limit reached on tokens per minute (TPM): Limit 8000", "minute"),
    ],
)
def test_groq_429_scope(message: str, scope: str) -> None:
    p = GroqProvider(
        api_key="k",
        model="m",
        client=client(429, {"error": {"message": message}}, {"retry-after": "12"}),
    )
    with pytest.raises(RateLimited) as exc:
        p.generate(simple_request())
    assert exc.value.scope == scope
    assert exc.value.retry_after_s == 12


def test_gemini_signs_tool_calls_another_model_made() -> None:
    # Live run 2026-12-05: a Groq fallback turn's call had no signature, so Gemini answered 400.
    p = GeminiProvider(api_key="g", model="gemini-3.5-flash-lite")
    groq_calls = [
        ToolCall(id="a", name="read_file", arguments={"path": "a.ts"}),
        ToolCall(id="b", name="read_file", arguments={"path": "b.ts"}),
    ]
    gemini_call = ToolCall(id="c", name="run_tests", provider_meta={"thoughtSignature": "real"})
    body = p.build_body(
        LLMRequest(
            messages=[
                Message(role="user", content="fix it"),
                Message(role="assistant", tool_calls=groq_calls),
                Message(role="tool", name="read_file", tool_call_id="a", content="x"),
                Message(role="assistant", tool_calls=[gemini_call]),
                Message(role="tool", name="run_tests", tool_call_id="c", content="ok"),
            ]
        )
    )
    foreign, own = body["contents"][1]["parts"], body["contents"][3]["parts"]
    assert foreign[0]["thoughtSignature"] == "skip_thought_signature_validator"
    assert "thoughtSignature" not in foreign[1]  # only the first call of a turn needs one
    assert own[0]["thoughtSignature"] == "real"  # Gemini's own signature is never replaced


def test_gemini_body_parse_and_thought_signature() -> None:
    c = client(200, GEMINI_OK)
    p = GeminiProvider(api_key="g", model="gemini-3.5-flash-lite", client=c)
    resp = p.generate(simple_request(max_output_tokens=50))
    sent = json.loads(c.calls[0].content)  # type: ignore[attr-defined]
    assert sent["systemInstruction"]["parts"][0]["text"] == "rules"
    assert sent["contents"] == [{"role": "user", "parts": [{"text": "hi"}]}]
    assert sent["generationConfig"]["maxOutputTokens"] == 50
    assert c.calls[0].headers["x-goog-api-key"] == "g"  # type: ignore[attr-defined]
    assert str(c.calls[0].url).endswith("/models/gemini-3.5-flash-lite:generateContent")  # type: ignore[attr-defined]
    assert resp.text == "hello"  # thought parts dropped
    assert resp.usage.output_tokens == 10  # candidates + thoughts
    call = resp.tool_calls[0]
    assert call.name == "read_file" and call.arguments == {"path": "a.ts"}
    assert call.provider_meta == {"thoughtSignature": "sig123"}

    # The signature must be echoed back on the next turn.
    follow = LLMRequest(
        messages=[
            Message(role="user", content="hi"),
            Message(role="assistant", tool_calls=[call]),
            Message(role="tool", name="read_file", tool_call_id=call.id, content="x"),
            Message(role="tool", name="read_file", tool_call_id=call.id, content="y"),
        ]
    )
    body = p.build_body(follow)
    assert body["contents"][1]["parts"][0]["thoughtSignature"] == "sig123"
    assert len(body["contents"]) == 3  # consecutive tool results merged into one user turn
    assert len(body["contents"][2]["parts"]) == 2


def test_gemini_429_daily_quota() -> None:
    err = {
        "error": {
            "code": 429,
            "details": [
                {
                    "@type": "type.googleapis.com/google.rpc.QuotaFailure",
                    "violations": [
                        {"quotaId": "GenerateRequestsPerDayPerProjectPerModel-FreeTier"}
                    ],
                },
                {"@type": "type.googleapis.com/google.rpc.RetryInfo", "retryDelay": "41s"},
            ],
        }
    }
    p = GeminiProvider(api_key="g", model="m", client=client(429, err))
    with pytest.raises(RateLimited) as exc:
        p.generate(simple_request())
    assert exc.value.scope == "day"
    assert exc.value.retry_after_s == 41


def test_cassette_record_then_replay_without_network(tmp_path: Path) -> None:
    store = CassetteStore(tmp_path)
    rec = GroqProvider(
        api_key="k", model="m", cassettes=store, cassette_mode="record", client=client(200, GROQ_OK)
    )
    original = rec.generate(simple_request())
    files = list((tmp_path / "groq").glob("*.json"))
    assert len(files) == 1
    assert "Bearer" not in files[0].read_text(encoding="utf-8")  # no keys in cassettes

    replay = GroqProvider(
        api_key=None, model="m", cassettes=store, cassette_mode="replay", client=exploding_client()
    )
    again = replay.generate(simple_request())
    assert again.from_cassette
    assert again.text == original.text
    assert again.usage == original.usage

    with pytest.raises(CassetteMiss):
        replay.generate(LLMRequest(messages=[Message(role="user", content="different")]))


def test_errors_are_not_recorded(tmp_path: Path) -> None:
    store = CassetteStore(tmp_path)
    p = GroqProvider(
        api_key="k",
        model="m",
        cassettes=store,
        cassette_mode="record",
        client=client(429, {"error": {"message": "per minute"}}),
    )
    with pytest.raises(RateLimited):
        p.generate(simple_request())
    assert not (tmp_path / "groq").exists()


@pytest.mark.parametrize(
    ("raw", "seconds"),
    [
        ("2m59.56s", 179.56),
        ("7.66s", 7.66),
        ("1h2m", 3720.0),
        ("450ms", 0.45),
        ("12", 12.0),
        (None, None),
        ("junk", None),
    ],
)
def test_parse_duration(raw: str | None, seconds: float | None) -> None:
    got = parse_duration_s(raw)
    assert got == (pytest.approx(seconds) if seconds is not None else None)


def test_snapshot_absent_without_headers() -> None:
    assert snapshot_from_headers({"content-type": "application/json"}) is None


def test_cassette_write_failure_still_returns_response(tmp_path: Path) -> None:
    blocker = tmp_path / "not_a_dir"
    blocker.write_text("x", encoding="utf-8")  # a file where the cassette folder should be
    p = GroqProvider(
        api_key="k",
        model="m",
        cassettes=CassetteStore(blocker),
        cassette_mode="record",
        client=client(200, GROQ_OK),
    )
    assert p.generate(simple_request()).text == "hello"


@pytest.mark.parametrize(
    ("status", "transient"), [(503, True), (500, True), (408, True), (400, False), (403, False)]
)
def test_http_errors_say_whether_a_retry_can_help(status: int, transient: bool) -> None:
    err = {"error": {"message": "overloaded" if transient else "bad request"}}
    for p in (
        GeminiProvider(api_key="g", model="m", client=client(status, err)),
        GroqProvider(api_key="q", model="m", client=client(status, err)),
    ):
        with pytest.raises(ProviderError) as exc:
            p.generate(simple_request())
        assert exc.value.transient is transient, (p.provider_name, status)


def test_network_timeouts_are_transient() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ReadTimeout("The read operation timed out", request=request)

    p = GeminiProvider(
        api_key="g", model="m", client=httpx.Client(transport=httpx.MockTransport(handler))
    )
    with pytest.raises(ProviderError, match="transport error: ReadTimeout") as exc:
        p.generate(simple_request())
    assert exc.value.transient


def _quota_429(per: str) -> dict[str, Any]:
    return {
        "error": {
            "code": 429,
            "details": [
                {
                    "@type": "type.googleapis.com/google.rpc.QuotaFailure",
                    "violations": [
                        {"quotaId": f"GenerateRequests{per}PerProjectPerModel-FreeTier"}
                    ],
                },
                {"@type": "type.googleapis.com/google.rpc.RetryInfo", "retryDelay": "30s"},
            ],
        }
    }


OK_BODY = {
    "candidates": [{"content": {"parts": [{"text": "hi"}]}, "finishReason": "STOP"}],
    "usageMetadata": {"promptTokenCount": 3, "candidatesTokenCount": 1, "totalTokenCount": 4},
}


def test_gemini_moves_to_the_second_key_when_the_first_is_spent_for_the_day() -> None:
    seen: list[str] = []
    spent = {"k1"}

    def handler(req: httpx.Request) -> httpx.Response:
        key = req.headers["x-goog-api-key"]
        seen.append(key)
        if key in spent:
            return httpx.Response(429, json=_quota_429("PerDay"))
        return httpx.Response(200, json=OK_BODY)

    p = GeminiProvider(
        api_key="k1",
        extra_keys=["k2"],
        model="m",
        client=httpx.Client(transport=httpx.MockTransport(handler)),
    )
    assert p.generate(simple_request()).text == "hi"
    assert p.generate(simple_request()).text == "hi"
    assert seen == ["k1", "k2", "k2"]  # k1 is set aside for the rest of the quota day

    spent.add("k2")  # both spent: the daily limit is reported, as with one key
    with pytest.raises(RateLimited) as exc:
        p.generate(simple_request())
    assert exc.value.scope == "day"


def test_gemini_minute_limits_do_not_switch_keys() -> None:
    seen: list[str] = []

    def handler(req: httpx.Request) -> httpx.Response:
        seen.append(req.headers["x-goog-api-key"])
        return httpx.Response(429, json=_quota_429("PerMinute"))

    p = GeminiProvider(
        api_key="k1",
        extra_keys=["k2"],
        model="m",
        client=httpx.Client(transport=httpx.MockTransport(handler)),
    )
    with pytest.raises(RateLimited) as exc:
        p.generate(simple_request())
    assert exc.value.scope == "minute" and seen == ["k1"]
