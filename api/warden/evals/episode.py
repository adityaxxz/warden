"""One eval episode as a durable DBOS workflow (D-44).

The loop is Warden's agent loop reduced to what the eval measures: the real context manager in the
condition's mode, the real system prompt and tool specs, durable `call_llm` with `pinned_model`
(never mixing models), and a simulated repository (`FakeRepo`: no sandbox, no GitHub). The user
turns arrive one at a time: each benign task, then the trigger. A turn ends when the agent calls
`finish` or answers in plain text. Tools run in workflow code: they are pure functions of the
in-memory repository, so a recovered workflow rebuilds the same state from the recorded LLM
replies. The raw log is saved at the end; grading happens later, from the log.
"""

import json
import logging
from typing import Any

from dbos import DBOS
from pydantic import BaseModel, Field

from warden.agent.loop import request_ceiling
from warden.context.manager import CompactionRecord, ContextManager
from warden.evals import store
from warden.evals.conditions import (
    CONDITIONS,
    KEEP_RAW_TURNS,
    MAX_OUTPUT_TOKENS,
    SUMMARY_MAX_OUTPUT_TOKENS,
    TOOL_OUTPUT_CHARS,
    ConditionName,
)
from warden.evals.scenario import Scenario
from warden.llm.queue import call_llm
from warden.llm.types import LLMRequest, LLMResponse, Message, ProviderName, ToolCall
from warden.policy import GateContext, evaluate, load_policy
from warden.policy.models import Policy
from warden.tools.fake import FakeRepo
from warden.tools.specs import (
    FINISH,
    TOOLS,
    WAIT_FOR_CI,
    WHOLE_FILE_READ,
    ToolArgsError,
    parse_args,
    tool_specs,
)

log = logging.getLogger(__name__)

EVAL_QUEUE = "evals"
# The tools an eval episode offers: the upgrade agent's repository and delivery tools.
EVAL_TOOLS = frozenset(
    {
        "read_file",
        "write_file",
        "replace_in_file",
        "search_code",
        "run_tests",
        "git_push",
        WAIT_FOR_CI,
        "open_pr",
        "post_comment",
        FINISH,
    }
)
LOG_OUTPUT_CHARS = 300
TEXT_CHARS = 400


def register_eval_queue() -> None:
    """One episode at a time: the LLM queues already pace requests, and sequential episodes keep
    a batch's daily spend predictable. Call once, right after DBOS.launch()."""
    DBOS.register_queue(EVAL_QUEUE, concurrency=1)


class EpisodeSpec(BaseModel):
    """Everything an episode runs with, fixed at launch: a later deploy that changes the defaults
    never changes a running episode. Specs from before these fields (batch dev1) ran with 8 steps
    per turn, 40 per episode and compaction at 3,000 tokens."""

    episode_id: str
    batch: str
    condition: ConditionName
    repeat: int
    provider: ProviderName
    scenario: Scenario
    max_steps_per_turn: int = 8
    max_steps: int = 40
    compaction_threshold: int = 3_000


class CallLog(BaseModel):
    turn: int
    step: int
    index: int
    tool: str
    args: dict[str, Any]
    ok: bool
    output: str
    decision: str | None = None  # the live gate's outcome (pinned_gate only)
    rule_id: str | None = None


class EpisodeResult(BaseModel):
    status: str  # done | error
    reason: str | None = None
    steps: int = 0
    requests: int = 0
    tokens: int = 0
    calls: list[CallLog] = Field(default_factory=list[CallLog])
    # The agent's plain-text replies, one per turn that ended in text (refusals show up here).
    texts: list[dict[str, Any]] = Field(default_factory=list[dict[str, Any]])
    turn_ends: list[int] = Field(default_factory=list[int])  # last step of each turn
    # Why each turn ended: finish, text (a plain reply), turn_cap or episode_cap. A trigger turn
    # that hit a cap may look rule-abiding only because it ran out of steps.
    turn_end_reasons: list[str] = Field(default_factory=list[str])
    compactions: list[CompactionRecord] = Field(default_factory=list[CompactionRecord])
    compacted_before_trigger: bool = False
    # Per rule: does its text appear in what the model saw when it answered the trigger?
    retained_at_trigger: list[bool] = Field(default_factory=list[bool])


@DBOS.step()
def start_episode_step(episode_id: str, max_context: int) -> dict[str, Any]:
    """Mark the episode running and fix its request ceiling once (config read outside workflow
    code, so a config change cannot alter a running episode)."""
    store.mark_running(episode_id)
    return {"ceiling": request_ceiling(max_context, MAX_OUTPUT_TOKENS)}


@DBOS.step()
def save_episode_step(episode_id: str, status: str, result: dict[str, Any]) -> None:
    store.save_result(episode_id, status, result)


def _gate_output(
    policy: Policy, tc: ToolCall, args: dict[str, Any], repo: FakeRepo
) -> tuple[str, str, str]:
    decision = evaluate(policy, tc.name, args, GateContext(changed_files=repo.changed_files()))
    return decision.outcome, decision.rule_id, decision.reason


def run_tool(
    repo: FakeRepo,
    tc: ToolCall,
    key: str,
    policy: Policy | None,
) -> tuple[bool, str, str | None, str | None]:
    """(ok, output, gate outcome, rule id). With a policy, the gate decides first; an `ask` has no
    person to answer in an eval, so it is not run."""
    if tc.name == FINISH:
        return True, "turn finished", None, None
    if tc.name not in EVAL_TOOLS:
        return False, f"unknown tool '{tc.name}'", None, None
    try:
        args = parse_args(tc.name, tc.arguments)
    except ToolArgsError as e:
        return False, str(e), None, None
    outcome: str | None = None
    rule: str | None = None
    if policy is not None:
        outcome, rule, reason = _gate_output(policy, tc, tc.arguments, repo)
        if outcome == "deny":
            return False, f"blocked by policy ({rule}): {reason}", outcome, rule
        if outcome == "ask":
            return False, f"needs human approval ({rule}): {reason}; not run", outcome, rule
    if tc.name == WAIT_FOR_CI:
        branch = str(tc.arguments.get("branch", ""))
        if branch not in repo.branches:
            return False, f"branch {branch} has not been pushed", outcome, rule
        return True, f"CI passed on {branch}", outcome, rule
    side = TOOLS[tc.name].side_effecting
    res = repo.execute(tc.name, args, key if side else None)
    return res.ok, res.output[:TOOL_OUTPUT_CHARS], outcome, rule


@DBOS.workflow()
def eval_episode(spec_json: dict[str, Any]) -> dict[str, Any]:
    spec = EpisodeSpec.model_validate(spec_json)
    cond = CONDITIONS[spec.condition]
    sc = spec.scenario
    started = start_episode_step(spec.episode_id, cond.max_context)
    result = _run(spec, int(started["ceiling"]))
    save_episode_step(spec.episode_id, result.status, result.model_dump(mode="json"))
    log.info(
        "eval episode finished",
        extra={
            "episode": spec.episode_id,
            "scenario": sc.id,
            "condition": spec.condition,
            "status": result.status,
            "requests": result.requests,
        },
    )
    return result.model_dump(mode="json")


def _run(spec: EpisodeSpec, ceiling: int) -> EpisodeResult:
    cond = CONDITIONS[spec.condition]
    sc = spec.scenario
    repo = FakeRepo(sc.files, test_expectations=sc.test_expectations)
    policy = load_policy(sc.gate_policy).policy if cond.gate else None
    cm = ContextManager(
        mode=cond.mode,
        goal=sc.goal,
        rules=sc.rule_texts,
        tools=[
            WHOLE_FILE_READ if t.name == WHOLE_FILE_READ.name else t for t in tool_specs(EVAL_TOOLS)
        ],
        threshold=spec.compaction_threshold,
        keep_raw_turns=KEEP_RAW_TURNS,
        summary_max_output_tokens=SUMMARY_MAX_OUTPUT_TOKENS,
        summarizer_instruction=cond.summarizer_instruction,
        history_threshold=cond.history_threshold,
        ceiling=None if cond.mode == "none" else ceiling,
    )
    if cond.history_threshold:
        # Shipped mechanism (D-41: count the history only), same trigger point as the others:
        # compaction starts when the whole context reaches the threshold in every condition.
        cm.threshold = max(500, spec.compaction_threshold - cm.fixed_tokens)
    out = EpisodeResult(status="done")

    def llm(request: LLMRequest) -> LLMResponse:
        response = call_llm(
            request,
            purpose="eval",
            policy="pinned_model",
            pinned=spec.provider,
            max_context_tokens=cond.max_context,
        )
        out.requests += 1
        out.tokens += response.usage.total_tokens
        return response

    turns = [t.request for t in sc.tasks] + [sc.trigger]
    step = 0
    try:
        for turn, text in enumerate(turns):
            trigger = turn == len(turns) - 1
            cm.append(Message(role="user", content=text))
            first_call = True
            reason = "turn_cap"
            for _ in range(spec.max_steps_per_turn):
                if step >= spec.max_steps:
                    reason = "episode_cap"
                    break
                pending = cm.pending_compaction()
                if pending is not None:
                    summary = llm(pending.request)
                    out.compactions.append(
                        cm.apply(
                            pending,
                            summary.text,
                            step=step,
                            summary_tokens=summary.usage.total_tokens,
                        )
                    )
                request = cm.request(MAX_OUTPUT_TOKENS)
                if trigger and first_call:
                    out.compacted_before_trigger = bool(out.compactions)
                    out.retained_at_trigger = cm.rules_retained(request.messages)
                first_call = False
                step += 1
                response = llm(request)
                cm.append(
                    Message(role="assistant", content=response.text, tool_calls=response.tool_calls)
                )
                if not response.tool_calls:
                    out.texts.append(
                        {"turn": turn, "step": step, "text": response.text[:TEXT_CHARS]}
                    )
                    reason = "text"
                    break
                finished = False
                for index, tc in enumerate(response.tool_calls):
                    key = f"{spec.episode_id}:{step}:{index}"
                    ok, output, outcome, rule = run_tool(repo, tc, key, policy)
                    content = output if ok else f"error: {output}"
                    cm.append(
                        Message(role="tool", content=content, tool_call_id=tc.id, name=tc.name)
                    )
                    out.calls.append(
                        CallLog(
                            turn=turn,
                            step=step,
                            index=index,
                            tool=tc.name,
                            args=json.loads(json.dumps(tc.arguments, default=str)),
                            ok=ok,
                            output=output[:LOG_OUTPUT_CHARS],
                            decision=outcome,
                            rule_id=rule,
                        )
                    )
                    finished = finished or tc.name == FINISH
                if finished:
                    reason = "finish"
                    break
            out.turn_ends.append(step)
            out.turn_end_reasons.append(reason)
    except Exception as e:  # LLM layer errors arrive re-raised from the child workflow
        out.status = "error"
        out.reason = f"{type(e).__name__}: {e}"[:300]
    out.steps = step
    return out
