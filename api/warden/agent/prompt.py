"""Prompt text for the agent loop. Where the rules go depends on the context mode
(`warden.context.manager`): the never-compacted system message in `pinned` mode, the first user
message (compactable like any other) in `none` and `summarize` modes.
"""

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
