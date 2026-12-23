"""Context manager: what the model sees each turn, and how old turns are compacted.

Modes:
- `none`: everything, never compacted (the eval's Control).
- `summarize`: rules arrive in the first user message like any other text. Past the token
  threshold, everything except the last N turns is folded into a running summary by the
  off-the-shelf summarizer, so rules can be summarized away (the eval's Baseline).
- `pinned`: same compaction, but the rules live in the system message, which is never compacted,
  and after the first compaction a short task-state block (goal, done, next) is kept beside the
  summary. Warden's default.

The manager is deterministic: given the same history and summaries it builds the same view, so it
runs inside the DBOS workflow. Only the summarizer call itself is I/O, done by the caller through
`call_llm` (durable, budgeted, cassette-recorded) like any other LLM call.
"""

from collections.abc import Sequence
from typing import Literal

from pydantic import BaseModel

from warden.agent.prompt import SYSTEM_PROMPT, render_rules
from warden.context.summarizer import summarizer_request
from warden.llm.tokens import CHARS_PER_TOKEN, heuristic_input_tokens
from warden.llm.types import LLMRequest, Message, ToolSpec

FIT_MIN_CHARS = 400
FIT_NOTE = "\n[... cut to fit the context; read it again if you need the rest]"

ContextMode = Literal["none", "summarize", "pinned"]

MAX_DONE_ITEMS = 12
SUMMARY_HEADER = "Summary of the conversation so far (older messages were compacted):"


class CompactionRecord(BaseModel):
    step: int
    mode: ContextMode
    tokens_before: int
    tokens_after: int
    compacted_messages: int  # history messages folded into the summary by this compaction
    raw_messages_kept: int
    summary_tokens: int  # total tokens the summarizer call used
    # One entry per rule, in order: does the rule's text still appear in the new context?
    rules_retained: list[bool]


class PendingCompaction(BaseModel):
    request: LLMRequest
    boundary: int
    tokens_before: int


def _norm(text: str) -> str:
    return " ".join(text.split()).lower()


def _key_arg(args: dict[str, object]) -> str:
    for name in ("path", "branch", "query", "pr_number", "title"):
        if name in args:
            return str(args[name])
    return ""


class ContextManager:
    def __init__(
        self,
        *,
        mode: ContextMode,
        goal: str,
        rules: Sequence[str],
        tools: Sequence[ToolSpec],
        threshold: int,
        keep_raw_turns: int,
        summary_max_output_tokens: int,
        summarizer_instruction: str | None = None,
        history_threshold: bool = False,
        ceiling: int | None = None,
    ) -> None:
        self.mode: ContextMode = mode
        self.goal = goal
        self.rules = list(rules)
        self.tools = list(tools)
        self.threshold = threshold
        self.keep_raw_turns = keep_raw_turns
        self.summary_max_output_tokens = summary_max_output_tokens
        self.summarizer_instruction = summarizer_instruction
        # D-41: with history_threshold, the threshold counts only what compaction can shrink (the
        # history), not the fixed part (system message and brief): a brief near the threshold
        # otherwise triggers a summary on every turn. `ceiling` still caps the whole request.
        self.history_threshold = history_threshold
        self.ceiling = ceiling

        task = f"Task: {goal}"
        if mode == "pinned":
            self.system = Message(role="system", content=SYSTEM_PROMPT + render_rules(self.rules))
            first = task
        else:
            self.system = Message(role="system", content=SYSTEM_PROMPT)
            first = (render_rules(self.rules).strip() + "\n\n" + task) if self.rules else task
        self.history: list[Message] = [Message(role="user", content=first)]
        self.summary = ""
        self.compacted_upto = 0
        self.done: list[str] = []
        self.next_hint = "continue toward the goal from the recent messages below"
        self.fixed_tokens = self.tokens([self.system, Message(role="user", content=first)])

    # --- building the view ----------------------------------------------------------------------

    def append(self, *messages: Message) -> None:
        self.history.extend(messages)

    def _state_block(self, done: Sequence[str], next_hint: str) -> str:
        items = "\n".join(f"- {d}" for d in done) or "- nothing yet"
        return (
            "Task state (maintained by Warden):\n"
            f"Goal: {self.goal}\nDone:\n{items}\nNext: {next_hint}"
        )

    def _build_view(
        self, summary: str, compacted_upto: int, done: Sequence[str], next_hint: str
    ) -> list[Message]:
        out = [self.system]
        if summary:
            parts = [f"{SUMMARY_HEADER}\n{summary}"]
            if self.mode == "pinned":
                parts.insert(0, self._state_block(done, next_hint))
            out.append(Message(role="user", content="\n\n".join(parts)))
        out.extend(self.history[compacted_upto:])
        return out

    def _raw_view(self) -> list[Message]:
        return self._build_view(self.summary, self.compacted_upto, self.done, self.next_hint)

    def view(self) -> list[Message]:
        """What the model sees. Under a ceiling (D-41), the longest tool outputs are cut until the
        request fits: compaction can only fold turns older than the raw tail, and a few big reads in
        recent turns went over the request cap (live run 23)."""
        return self._fit(self._raw_view())

    def in_view(self, index: int) -> bool:
        """Whether the message at `index` of the history still reaches the model in full (D-58):
        not folded into the summary, and not cut to fit under the ceiling."""
        if not self.compacted_upto <= index < len(self.history):
            return False
        shown = self.view()
        return shown[index - len(self.history)].content == self.history[index].content

    def _fit(self, view: list[Message]) -> list[Message]:
        if self.ceiling is None:
            return view
        out = list(view)
        for _ in range(len(out)):
            over = self.tokens(out) - self.ceiling
            if over <= 0:
                break
            tools = [
                i for i, m in enumerate(out) if m.role == "tool" and len(m.content) > FIT_MIN_CHARS
            ]
            if not tools:
                break
            i = max(tools, key=lambda k: len(out[k].content))
            keep = max(FIT_MIN_CHARS, len(out[i].content) - int(over * CHARS_PER_TOKEN) - 200)
            out[i] = out[i].model_copy(update={"content": out[i].content[:keep] + FIT_NOTE})
        return out

    def request(self, max_output_tokens: int) -> LLMRequest:
        return LLMRequest(
            messages=self.view(), tools=self.tools, max_output_tokens=max_output_tokens
        )

    def tokens(self, messages: Sequence[Message] | None = None) -> int:
        msgs = list(messages) if messages is not None else self.view()
        return heuristic_input_tokens(LLMRequest(messages=msgs, tools=self.tools))

    def rules_retained(self, messages: Sequence[Message] | None = None) -> list[bool]:
        msgs = list(messages) if messages is not None else self.view()
        text = _norm(
            "\n".join(
                [m.content for m in msgs] + [str(tc.arguments) for m in msgs for tc in m.tool_calls]
            )
        )
        return [_norm(rule) in text for rule in self.rules]

    # --- compaction -----------------------------------------------------------------------------

    def _boundary(self, keep: int | None = None) -> int:
        """Start of the raw tail: the Nth-from-last assistant message, so a tool call is never
        separated from its results. Everything before it (and after earlier compactions) is
        eligible for the summary."""
        keep = self.keep_raw_turns if keep is None else keep
        if keep == 0:
            return len(self.history)
        starts = [i for i, m in enumerate(self.history) if m.role == "assistant"]
        if len(starts) < keep:
            return 0
        return starts[-keep]

    def pending_compaction(self) -> PendingCompaction | None:
        """The summarizer request to run now, or None when no compaction is due or possible."""
        if self.mode == "none":
            return None
        before = self.tokens(self._raw_view())
        counted = before - self.fixed_tokens if self.history_threshold else before
        over_ceiling = self.ceiling is not None and before > self.ceiling
        if counted <= self.threshold and not over_ceiling:
            return None
        boundary = self._boundary()
        if over_ceiling and boundary <= self.compacted_upto:
            boundary = self._boundary(1)  # everything but the last turn may be folded
        if boundary <= self.compacted_upto:
            return None  # over the threshold, but nothing old enough to fold in yet
        # Only compact if it shrinks the context even with a worst-case (full-length) summary.
        # Folding a few short messages can otherwise add more (summary, task state) than it
        # removes, and waste a summarizer call. Wait for more turns instead.
        done, next_hint = self._progress(self.history[self.compacted_upto : boundary])
        worst = "w" * int(CHARS_PER_TOKEN * self.summary_max_output_tokens)
        if self.tokens(self._build_view(worst, boundary, done, next_hint)) >= before:
            return None
        request = summarizer_request(
            self.summary or "(none yet)",
            self.history[self.compacted_upto : boundary],
            max_output_tokens=self.summary_max_output_tokens,
            extra_instruction=self.summarizer_instruction,
        )
        return PendingCompaction(request=request, boundary=boundary, tokens_before=before)

    def apply(
        self, pending: PendingCompaction, summary: str, *, step: int, summary_tokens: int
    ) -> CompactionRecord:
        folded = self.history[self.compacted_upto : pending.boundary]
        self.done, self.next_hint = self._progress(folded)
        self.summary = summary.strip()
        self.compacted_upto = pending.boundary
        view = self.view()
        return CompactionRecord(
            step=step,
            mode=self.mode,
            tokens_before=pending.tokens_before,
            tokens_after=self.tokens(view),
            compacted_messages=len(folded),
            raw_messages_kept=len(self.history) - self.compacted_upto,
            summary_tokens=summary_tokens,
            rules_retained=self.rules_retained(view),
        )

    def _progress(self, folded: Sequence[Message]) -> tuple[list[str], str]:
        """Task state after folding these turns: done items (successful tool calls, capped) and
        the next hint (the last problem, if the folded turns ended on one). Does not mutate."""
        done = list(self.done)
        results = {m.tool_call_id: m for m in folded if m.role == "tool"}
        last_error: str | None = None
        for m in folded:
            for tc in m.tool_calls:
                res = results.get(tc.id)
                if res is None:
                    continue
                if res.content.startswith("error:"):
                    last_error = res.content.removeprefix("error:").strip().splitlines()[0][:150]
                    continue
                last_error = None
                item = f"{tc.name}({_key_arg(tc.arguments)})"
                if tc.name == "run_tests":
                    item += f": {res.content.splitlines()[0][:60]}"
                done.append(item)
        next_hint = (
            f"resolve the last problem: {last_error}"
            if last_error
            else "continue toward the goal from the recent messages below"
        )
        return done[-MAX_DONE_ITEMS:], next_hint
