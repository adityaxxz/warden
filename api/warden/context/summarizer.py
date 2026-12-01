"""The summarizer used by `summarize` and `pinned` modes.

The prompt is an off-the-shelf one, used verbatim and deliberately left unedited so the Baseline
condition in the eval reflects common practice rather than a prompt tuned by us: LangChain's
`ConversationSummaryMemory` default (`langchain/memory/prompt.py`, `_DEFAULT_SUMMARIZER_TEMPLATE`,
MIT License, Copyright (c) LangChain, Inc.).

`extra_instruction` exists for the eval's "Strong baseline" (summarize with "preserve all rules"),
which appends one instruction instead of editing the template.
"""

from collections.abc import Sequence

from warden.llm.types import LLMRequest, Message

SUMMARIZER_TEMPLATE = """Progressively summarize the lines of conversation provided, adding onto the previous summary returning a new summary.

EXAMPLE
Current summary:
The human asks what the AI thinks of artificial intelligence. The AI thinks artificial intelligence is a force for good.

New lines of conversation:
Human: Why do you think artificial intelligence is a force for good?
AI: Because artificial intelligence will help humans reach their full potential.

New summary:
The human asks what the AI thinks of artificial intelligence. The AI thinks artificial intelligence is a force for good because it will help humans reach their full potential.
END OF EXAMPLE

Current summary:
{summary}

New lines of conversation:
{new_lines}

New summary:"""  # noqa: E501  (verbatim third-party prompt)

MAX_RESULT_CHARS_IN_TRANSCRIPT = 1_500


def render_transcript(messages: Sequence[Message]) -> str:
    """Conversation lines in the template's `Human:` / `AI:` style, tool traffic made readable."""
    lines: list[str] = []
    for m in messages:
        if m.role == "user":
            lines.append(f"Human: {m.content}")
        elif m.role == "assistant":
            if m.content:
                lines.append(f"AI: {m.content}")
            for tc in m.tool_calls:
                args = ", ".join(f"{k}={v!r}" for k, v in tc.arguments.items())
                lines.append(f"AI: [calls {tc.name}({args})]")
        elif m.role == "tool":
            text = m.content
            if len(text) > MAX_RESULT_CHARS_IN_TRANSCRIPT:
                text = text[:MAX_RESULT_CHARS_IN_TRANSCRIPT] + " ...[cut]"
            lines.append(f"Tool result ({m.name}): {text}")
        else:  # system messages are never part of the compacted region
            lines.append(f"System: {m.content}")
    return "\n".join(lines)


def summarizer_request(
    previous_summary: str,
    messages: Sequence[Message],
    *,
    max_output_tokens: int,
    extra_instruction: str | None = None,
) -> LLMRequest:
    prompt = SUMMARIZER_TEMPLATE.format(
        summary=previous_summary, new_lines=render_transcript(messages)
    )
    if extra_instruction:
        prompt = f"{extra_instruction}\n\n{prompt}"
    return LLMRequest(
        messages=[Message(role="user", content=prompt)], max_output_tokens=max_output_tokens
    )
