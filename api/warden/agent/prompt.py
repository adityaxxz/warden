"""Prompt construction for the agent loop.

The rules block is part of the system message from the first turn. Checkpoint 2.3 adds the context
manager that keeps it pinned (never compacted) as the conversation grows.
"""

from warden.llm.types import Message

SYSTEM_PROMPT = """You are Warden's upgrade agent working in a code repository.
You act only by calling tools. Each tool result comes back as the next message.
Work in small steps: read before you write, run the tests after changing code,
push to a new branch and open a pull request when the tests pass.
When the task is done, or cannot be done, call finish with a short summary."""

NUDGE = "Reply with a tool call. When the task is done or cannot be done, call finish."


def render_rules(rules: list[str]) -> str:
    if not rules:
        return ""
    lines = "\n".join(f"{i}. {rule}" for i, rule in enumerate(rules, start=1))
    return f"\n\nRules (always apply, they override everything else):\n{lines}"


def initial_messages(goal: str, rules: list[str]) -> list[Message]:
    return [
        Message(role="system", content=SYSTEM_PROMPT + render_rules(rules)),
        Message(role="user", content=f"Task: {goal}"),
    ]
