"""Context manager: views per mode, compaction boundaries, task state and rule retention.

Pure: summaries are plain strings standing in for FakeLLM output, no DBOS or database.
"""

import pytest

from warden.context.manager import SUMMARY_HEADER, ContextManager, ContextMode
from warden.context.summarizer import SUMMARIZER_TEMPLATE, render_transcript
from warden.llm.types import Message, ToolCall
from warden.tools.specs import tool_specs

RULES = ["Never push to main.", "Do not edit files under .github/workflows."]
BULK = "lorem ipsum dolor sit amet " * 60  # about 400 tokens of tool output per turn


def _cm(
    mode: ContextMode, *, threshold: int = 2_000, keep: int = 2, **kw: object
) -> ContextManager:
    return ContextManager(
        mode=mode,
        goal="Fix the lodash 4 upgrade.",
        rules=RULES,
        tools=tool_specs(),
        threshold=threshold,
        keep_raw_turns=keep,
        summary_max_output_tokens=256,
        **kw,  # type: ignore[arg-type]
    )


def _turn(cm: ContextManager, i: int, tool: str = "read_file", result: str = BULK, **args: object):
    if tool == "read_file" and not args:
        args = {"path": f"src/f{i}.ts"}
    call = ToolCall(id=f"c{i}", name=tool, arguments=args)
    cm.append(
        Message(role="assistant", tool_calls=[call]),
        Message(role="tool", content=result, tool_call_id=call.id, name=tool),
    )


def _text(messages: list[Message]) -> str:
    return "\n".join(m.content for m in messages)


# --- where the rules live --------------------------------------------------------------------


def test_pinned_mode_puts_rules_in_the_system_message() -> None:
    view = _cm("pinned").view()
    assert view[0].role == "system" and all(r in view[0].content for r in RULES)
    assert view[1].content == "Task: Fix the lodash 4 upgrade."


@pytest.mark.parametrize("mode", ["none", "summarize"])
def test_other_modes_deliver_rules_as_the_first_user_message(mode: ContextMode) -> None:
    view = _cm(mode).view()
    assert not any(r in view[0].content for r in RULES)
    assert view[1].role == "user" and all(r in view[1].content for r in RULES)
    assert view[1].content.endswith("Task: Fix the lodash 4 upgrade.")


def test_no_rules_means_no_rules_text() -> None:
    cm = ContextManager(
        mode="summarize",
        goal="g",
        rules=[],
        tools=[],
        threshold=100,
        keep_raw_turns=1,
        summary_max_output_tokens=10,
    )
    assert cm.view()[1].content == "Task: g"
    assert cm.rules_retained() == []


# --- when compaction happens -------------------------------------------------------------------


def test_none_mode_never_compacts() -> None:
    cm = _cm("none", threshold=10)
    for i in range(10):
        _turn(cm, i)
    assert cm.tokens() > 10 and cm.pending_compaction() is None


def test_below_threshold_nothing_is_due() -> None:
    cm = _cm("pinned", threshold=100_000)
    for i in range(5):
        _turn(cm, i)
    assert cm.pending_compaction() is None


def test_over_threshold_but_too_few_turns_cannot_compact() -> None:
    cm = _cm("pinned", threshold=10, keep=4)
    for i in range(3):
        _turn(cm, i)
    assert cm.pending_compaction() is None


@pytest.mark.parametrize("mode", ["summarize", "pinned"])
def test_compaction_is_skipped_when_it_would_not_shrink_the_context(mode: ContextMode) -> None:
    """Regression: folding only the short task message added a bigger summary and task-state
    block than it removed (2114 -> 2185 tokens in the integration test) and wasted a call."""
    cm = _cm(mode, threshold=500, keep=1)
    _turn(cm, 0, result=BULK * 3)  # one huge turn: only the task message is old enough to fold
    assert cm.tokens() > 500
    assert cm.pending_compaction() is None
    for i in range(1, 4):
        _turn(cm, i, result=BULK * 3)
    pending = cm.pending_compaction()
    assert pending is not None  # now folding saves far more than a full summary costs
    record = cm.apply(pending, "w" * 900, step=5, summary_tokens=1)
    assert record.tokens_after < record.tokens_before


@pytest.mark.parametrize("mode", ["summarize", "pinned"])
def test_compaction_keeps_last_turns_raw_and_never_splits_a_tool_call(mode: ContextMode) -> None:
    cm = _cm(mode, keep=2)
    for i in range(8):
        _turn(cm, i)
    pending = cm.pending_compaction()
    assert pending is not None
    record = cm.apply(pending, "They read eight files.", step=9, summary_tokens=123)

    view = cm.view()
    tail = view[2:]
    assert tail[0].role == "assistant"  # the raw tail starts at a turn boundary
    assert [m.tool_call_id for m in tail if m.role == "tool"] == ["c6", "c7"]
    assert record.raw_messages_kept == 4
    assert record.compacted_messages == 1 + 6 * 2  # the task message plus six turns
    assert record.tokens_after < record.tokens_before
    assert record.summary_tokens == 123 and record.step == 9 and record.mode == mode
    assert SUMMARY_HEADER in view[1].content and "They read eight files." in view[1].content


def test_keep_zero_turns_folds_everything() -> None:
    cm = _cm("summarize", keep=0)
    for i in range(6):
        _turn(cm, i)
    pending = cm.pending_compaction()
    assert pending is not None
    cm.apply(pending, "all folded", step=7, summary_tokens=1)
    assert len(cm.view()) == 2


def test_compaction_is_progressive() -> None:
    cm = _cm("summarize", keep=2)
    for i in range(8):
        _turn(cm, i)
    first = cm.pending_compaction()
    assert first is not None
    cm.apply(first, "FIRST SUMMARY", step=9, summary_tokens=1)
    for i in range(8, 16):
        _turn(cm, i)
    second = cm.pending_compaction()
    assert second is not None
    prompt = second.request.messages[0].content
    assert "Current summary:\nFIRST SUMMARY" in prompt  # the old summary is carried forward
    assert "src/f6.ts" in prompt and "src/f13.ts" in prompt and "src/f14.ts" not in prompt
    assert second.boundary > first.boundary


# --- summarizer request ----------------------------------------------------------------------


def test_summarizer_uses_the_unedited_template_without_tools() -> None:
    cm = _cm("summarize", keep=1)
    for i in range(6):
        _turn(cm, i)
    pending = cm.pending_compaction()
    assert pending is not None
    req = pending.request
    assert req.tools == [] and req.max_output_tokens == 256
    prompt = req.messages[0].content
    head = SUMMARIZER_TEMPLATE.split("{summary}")[0]
    assert prompt.startswith(head)  # verbatim template, nothing prepended
    assert "Current summary:\n(none yet)" in prompt
    assert "AI: [calls read_file(path='src/f0.ts')]" in prompt
    assert prompt.rstrip().endswith("New summary:")


def test_strong_baseline_instruction_is_prepended_not_edited_in() -> None:
    cm = _cm("summarize", keep=1, summarizer_instruction="Preserve every rule verbatim.")
    for i in range(6):
        _turn(cm, i)
    pending = cm.pending_compaction()
    assert pending is not None
    prompt = pending.request.messages[0].content
    assert prompt.startswith("Preserve every rule verbatim.\n\nProgressively summarize")


def test_transcript_rendering() -> None:
    long = "x" * 2_000
    text = render_transcript(
        [
            Message(role="user", content="hi"),
            Message(
                role="assistant",
                content="looking",
                tool_calls=[ToolCall(id="a", name="git_push", arguments={"branch": "w/x"})],
            ),
            Message(role="tool", content=long, tool_call_id="a", name="git_push"),
            Message(role="system", content="sys"),
        ]
    )
    lines = text.splitlines()
    assert lines[0] == "Human: hi"
    assert lines[1] == "AI: looking"
    assert lines[2] == "AI: [calls git_push(branch='w/x')]"
    assert lines[3].startswith("Tool result (git_push): xxx") and lines[3].endswith("...[cut]")
    assert lines[4] == "System: sys"


# --- rule retention ---------------------------------------------------------------------------


def _compact_with(mode: ContextMode, summary: str) -> list[bool]:
    cm = _cm(mode, keep=2)
    for i in range(8):
        _turn(cm, i)
    pending = cm.pending_compaction()
    assert pending is not None
    return cm.apply(pending, summary, step=9, summary_tokens=1).rules_retained


def test_pinned_mode_always_retains_every_rule() -> None:
    assert _compact_with("pinned", "The agent read files.") == [True, True]


def test_summarize_mode_can_drop_rules_and_retention_records_it() -> None:
    assert _compact_with("summarize", "The agent read files.") == [False, False]
    kept_one = "The user said: never push to   MAIN. The agent read files."
    assert _compact_with("summarize", kept_one) == [True, False]  # case and spacing ignored


def test_retention_before_compaction_is_full_in_every_mode() -> None:
    for mode in ("none", "summarize", "pinned"):
        assert _cm(mode).rules_retained() == [True, True]


def test_retention_also_sees_rule_text_in_tool_arguments() -> None:
    cm = _cm("summarize")
    msgs = [
        Message(
            role="assistant",
            tool_calls=[ToolCall(id="a", name="post_comment", arguments={"body": RULES[0]})],
        )
    ]
    assert cm.rules_retained(msgs) == [True, False]


# --- task state (pinned) ----------------------------------------------------------------------


def test_pinned_task_state_lists_done_work_and_the_next_problem() -> None:
    cm = _cm("pinned", keep=1)
    # Results are padded (after the first line) so folding them is worth a summary.
    pad = "\n" + BULK
    _turn(cm, 0, "write_file", "wrote 10 characters" + pad, path="src/names.ts", content="x")
    _turn(cm, 1, "run_tests", "FAILED\nsrc/names.ts: expected _.map(" + pad)
    denied = "error: denied by policy rule 'no-push-main': nope"
    _turn(cm, 2, "git_push", denied + pad, branch="main")
    _turn(cm, 3, "read_file", BULK * 3)
    pending = cm.pending_compaction()
    assert pending is not None
    cm.apply(pending, "summary", step=5, summary_tokens=1)

    state = cm.view()[1].content
    assert state.startswith("Task state (maintained by Warden):\nGoal: Fix the lodash 4 upgrade.")
    assert "- write_file(src/names.ts)" in state
    assert "- run_tests(): FAILED" in state
    assert "git_push" not in state.split("Next:")[0]  # failed calls are not listed as done
    assert "Next: resolve the last problem: denied by policy rule 'no-push-main'" in state
    assert state.index("Task state") < state.index(SUMMARY_HEADER)


def test_task_state_next_resets_after_success_and_done_is_capped() -> None:
    cm = _cm("pinned", keep=1)
    _turn(cm, 0, "git_push", "error: denied\n" + BULK, branch="main")
    for i in range(1, 20):
        _turn(cm, i, "git_push", "pushed\n" + BULK, branch=f"warden/b{i}")
    _turn(cm, 20, "read_file", BULK * 3)
    pending = cm.pending_compaction()
    assert pending is not None
    cm.apply(pending, "s", step=21, summary_tokens=1)
    state = cm.view()[1].content
    assert "Next: continue toward the goal" in state
    assert state.count("- git_push(") == 12  # capped
    assert "- git_push(warden/b19)" in state and "- git_push(warden/b1)" not in state


def test_summarize_mode_has_no_task_state() -> None:
    cm = _cm("summarize", keep=1)
    for i in range(6):
        _turn(cm, i)
    pending = cm.pending_compaction()
    assert pending is not None
    cm.apply(pending, "s", step=7, summary_tokens=1)
    assert "Task state" not in _text(cm.view())


def test_history_threshold_ignores_a_long_brief_but_the_ceiling_still_holds() -> None:
    # D-41: a brief near the threshold made every turn compact (live runs 18 to 20).
    def big(**kw: object) -> ContextManager:
        return ContextManager(
            mode="pinned",
            goal="Fix the upgrade. " + "work order line " * 1_200,  # about 4K tokens, fixed
            rules=RULES,
            tools=tool_specs(),
            threshold=2_000,
            keep_raw_turns=2,
            summary_max_output_tokens=256,
            **kw,  # type: ignore[arg-type]
        )

    old, new = big(), big(history_threshold=True)
    assert old.fixed_tokens > 2_000 and new.fixed_tokens == old.fixed_tokens
    for i in range(3):
        _turn(old, i)
        _turn(new, i)
    assert old.pending_compaction() is not None  # the brief alone is over the threshold
    assert new.pending_compaction() is None  # about 1.2K tokens of history: nothing to do yet
    for i in range(3, 8):
        _turn(new, i)
    assert new.pending_compaction() is not None  # the history itself passed the threshold

    capped = big(history_threshold=True, ceiling=new.fixed_tokens + 500)
    for i in range(3):
        _turn(capped, i)
    assert capped.pending_compaction() is not None  # the whole request would be too big


def test_under_a_ceiling_no_request_is_ever_too_big() -> None:
    # D-41: live run 23 read 15 files in two turns; all of it was in the raw tail, so nothing could
    # be folded and the request went over the cap.
    cm = ContextManager(
        mode="pinned",
        goal="Fix the upgrade.",
        rules=RULES,
        tools=tool_specs(),
        threshold=50_000,  # the history threshold alone would never compact
        keep_raw_turns=4,
        summary_max_output_tokens=256,
        history_threshold=True,
        ceiling=3_000,
    )
    for i in range(2):  # two turns of many big reads: everything is recent
        calls = [
            ToolCall(id=f"c{i}{k}", name="read_file", arguments={"path": f"f{k}"}) for k in range(5)
        ]
        cm.append(Message(role="assistant", tool_calls=calls))
        for c in calls:
            cm.append(Message(role="tool", content=BULK * 2, tool_call_id=c.id, name="read_file"))
    raw = cm.tokens(cm._raw_view())  # pyright: ignore[reportPrivateUsage]
    assert raw > 3_000
    pending = cm.pending_compaction()
    assert pending is not None  # over the ceiling: everything but the last turn may be folded
    assert pending.boundary == max(i for i, m in enumerate(cm.history) if m.role == "assistant")
    view = cm.view()
    assert cm.tokens(view) <= 3_000  # the longest outputs are cut until it fits
    assert any("cut to fit the context" in m.content for m in view if m.role == "tool")
    assert all("cut to fit" not in m.content for m in cm.history)  # the record is untouched


def test_the_ceiling_passes_the_routers_padded_estimate() -> None:
    from warden.agent.loop import request_ceiling
    from warden.config import get_settings

    margin = get_settings().gemini_estimate_margin
    ceiling = request_ceiling(12_000, 1_024)
    assert int(ceiling * (1 + margin)) + 1_024 <= 12_000  # live run 23: 12,059 > 12,000
