from warden.llm.tokens import estimate_gemini, estimate_groq
from warden.llm.types import LLMRequest, Message

# The 1.4 smoke-test request and the real usage each provider reported for it.
SMOKE = LLMRequest(
    messages=[
        Message(role="system", content="You are a terse assistant. Reply in at most five words."),
        Message(role="user", content="Say hello to Warden."),
    ],
    max_output_tokens=256,
)
GROQ_REAL_INPUT = 93
GEMINI_REAL_INPUT = 19


def test_groq_estimate_never_undercounts_real_input() -> None:
    assert estimate_groq(SMOKE) - SMOKE.max_output_tokens >= GROQ_REAL_INPUT


def test_gemini_estimate_never_undercounts_real_input() -> None:
    assert estimate_gemini(SMOKE, 0.15) - SMOKE.max_output_tokens >= GEMINI_REAL_INPUT


def test_estimates_include_max_output() -> None:
    small = LLMRequest(messages=[Message(role="user", content="hi")], max_output_tokens=1)
    big = small.model_copy(update={"max_output_tokens": 1001})
    assert estimate_groq(big) - estimate_groq(small) == 1000
    assert estimate_gemini(big, 0.15) - estimate_gemini(small, 0.15) == 1000
