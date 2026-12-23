"""The agent loop as a DBOS workflow (D-05: plain Python, DBOS owns the state).

Each turn: build the request, check the job's token cap, call the LLM through `call_llm` (a durable
child workflow: ledger, quota waits, fallback, cassettes), then run each requested tool as a DBOS
step. A completed step is checkpointed, so after a crash the workflow replays its result instead of
running the tool again. If the crash lands after the tool ran but before the checkpoint, the step
re-runs with the same idempotency key, and the backend returns the first result without repeating
the side effect. The audit row uses the same key, so it is written once too.

The policy gate (D-06) sits between parsing a tool call and executing it, inside `run_tool_step`.
The policy is read once, from the default branch, when the job starts; its hash is stored on the
job and its rules are fixed for the job's lifetime (also across recovery). A denial goes back to the
agent as a tool result naming the rule, so it can choose another route. `ask` opens an approval
and the job waits durably for a person (D-25): approved runs the call, rejected or expired comes
back to the agent as a tool result.

What the model sees each turn comes from the context manager (2.3): full history, a summary of old
turns, or a summary plus pinned rules and task state. The summarizer runs through `call_llm` too,
and its tokens count toward the job's token cap.
"""

import json
import logging
import re
from typing import Any, Literal

from dbos import DBOS
from pydantic import BaseModel, Field

from warden.agent.prompt import NUDGE, STALL_NUDGE, render_rules, repeat_notice
from warden.agent.revisits import EditHistory
from warden.config import get_settings
from warden.context.manager import CompactionRecord, ContextManager, ContextMode
from warden.db import approvals as approvals_db
from warden.db.jobs import (
    record_job_finished,
    record_job_started,
    record_job_stats,
    record_job_status,
    record_policy_hash,
)
from warden.llm.queue import call_llm
from warden.llm.router import Policy as RoutePolicy
from warden.llm.tokens import heuristic_input_tokens
from warden.llm.types import LLMRequest, LLMResponse, Message, ProviderName, Purpose, ToolCall
from warden.observability.audit import Actor, write_audit
from warden.observability.logging import bind_job_id
from warden.policy import Decision, GateContext, Policy, PolicyError, evaluate, load_policy
from warden.policy.evaluator import FILE_WRITE_TOOLS
from warden.policy.models import Bump
from warden.tools.base import (
    ApprovalNotifier,
    BehaviourSnapshot,
    CiLookup,
    Delivery,
    DiffSource,
    FlaggedLines,
    GreenState,
    GroupView,
    JobStats,
    ToolBackend,
    ToolResult,
    get_backend,
    job_stats,
)
from warden.tools.specs import (
    FINISH,
    RESOLVE_ITEM,
    TOOLS,
    FinishArgs,
    ResolveItemArgs,
    ToolArgsError,
    parse_args,
    tool_specs,
)
from warden.upgrade.advisor import review_feedback, review_request, review_verdict
from warden.upgrade.executor import (
    CLEANUP_RESERVE,
    INSTRUCTIONS,
    ITEM_TOOLS,
    MAX_GROUPS,
    Group,
    GroupOutcome,
    Status,
    baseline_errors,
    by_value,
    check_note,
    group_prompt,
    initial_errors,
    items_line,
    outcome_summary,
    remaining_errors,
    turn_limit,
    unresolved_flagged,
)
from warden.upgrade.trigger import as_dict, ci_topic, describe_ci

log = logging.getLogger(__name__)

JobStatus = Literal["succeeded", "failed", "blocked", "budget_exhausted"]

STALL_TURNS = 5
_REPEATABLE = frozenset(
    {"read_file", "search_code", "run_tests", "read_release_notes", "read_guide", "api_lookup"}
)


# Reads that no source edit can change (the guide, the release notes, installed type definitions
# unless the dependencies change).
_STABLE = frozenset({"read_guide", "read_release_notes", "api_lookup"})
_DEPENDENCY_FILES = frozenset({"package.json", "package-lock.json"})


def _signature(call: ToolCall) -> str | None:
    """Identity of a read-only call whose result only changes when a file changes."""
    if call.name not in _REPEATABLE:
        return None
    return call.name + json.dumps(call.arguments, sort_keys=True, default=str)


def forget_after_write(seen: dict[str, int], call: ToolCall) -> None:
    """A file was written: forget the earlier reads it can change (D-36). Reading another file
    again would return the same text, so those stay remembered; tests and searches always go."""
    path = str(call.arguments.get("path", ""))
    for sig in list(seen):
        name, _, args = sig.partition("{")
        if name == "read_file":
            if json.loads("{" + args).get("path") != path:
                continue
        elif name == "api_lookup":
            if path not in _DEPENDENCY_FILES:
                continue
        elif name in _STABLE:
            continue
        del seen[sig]


DELIVERY_RESERVE = 6  # D-41: steps left when Warden asks for the push and PR
CEILING_MARGIN = 200


def request_ceiling(max_context: int, max_output: int) -> int:
    """Largest view, in heuristic tokens, that passes the router's context check: Gemini pads the
    estimate by its margin and adds the output allowance (live run 23 hit 12,059 > 12,000)."""
    margin = get_settings().gemini_estimate_margin
    return int((max_context - max_output) / (1 + margin)) - CEILING_MARGIN


NOT_DELIVERED = (
    "not finished: this job has not opened a pull request yet. Push your work (git_push), "
    "wait_for_ci, then open_pr. If the upgrade cannot be done, finish with status failed."
)


NOT_PROVEN = (
    "not finished: this repository's policy opens no pull request, so the job is done when its "
    "pushed work is proven: run_tests passes, git_push, then wait_for_ci succeeds on that push. "
    "If the upgrade cannot be done, finish with status failed."
)


def pr_denied(policy: Policy, ctx: GateContext) -> bool:
    """D-47 amendment: the policy denies open_pr outright (an eval repository, D-45), so a job
    delivers by pushing proven work instead of opening a pull request."""
    probe = {"branch": "", "title": "", "body": ""}
    decision = evaluate(policy, "open_pr", probe, ctx)
    # Only an explicit deny rule of the repository's own policy counts: the fallback deny for a
    # tool no rule allows (builtin:default-deny) is a missing permission, not "no PRs here".
    return decision.outcome == "deny" and not (decision.rule_id or "").startswith("builtin:")


# D-50: run_tests reports compile errors as "TypeScript errors: N in M files" (failure_report)
# and test runners report "N failed" (vitest, jest) or "N failing" (mocha).
_TS_ERRORS = re.compile(r"TypeScript errors: (\d+)")
_FAILED_TESTS = re.compile(r"\b(\d+) (?:failed|failing)\b")
_PASSED_TESTS = re.compile(r"\b\d+ (?:passed|passing)\b")


def run_progress(output: str) -> tuple[int, int] | None:
    """How far a run_tests result is from passing, comparable across the job's runs: (2, compile
    errors), then (1, failing tests), then (0, 0) for a pass, so fixing the last compile error
    counts as progress even when it lets more tests run and fail. None when the output gives no
    count (an install failure, a timeout): that run neither grants nor resets anything.
    Every test passing while `npm test` still fails (a posttest lint) is (1, 0): closer than any
    failing test, not yet a pass (held-out martian, 2026-12-18)."""
    if output.startswith("PASSED"):
        return (0, 0)
    if m := _TS_ERRORS.search(output):
        return (2, int(m.group(1)))
    if m := _FAILED_TESTS.search(output):
        return (1, int(m.group(1)))
    if output.startswith("FAILED") and _PASSED_TESTS.search(output):
        return (1, 0)
    return None


def delivery_notice(left: int) -> str:
    return (
        f"Warden: {left} steps left and nothing pushed yet. If run_tests passes, finish the job "
        "now: git_push to the branch named in the task, wait_for_ci, open_pr, post_comment, "
        "finish. Warden opens a pull request only for a working upgrade (tests and CI passing); "
        "if you cannot get there in time, finish with status failed and say what is left."
    )


def push_hold(backend: object, flagged: list[tuple[str, str]], behaviour: bool) -> str:
    """Why the first git_push waits (D-36 flagged lines, D-40 behaviour), or "" to push now."""
    parts: list[str] = []
    if flagged and isinstance(backend, FlaggedLines):
        left = backend.unchanged_lines(flagged)
        if left:
            parts.append(hold_notice(left))
    if behaviour and isinstance(backend, BehaviourSnapshot):
        try:
            differs = backend.behaviour_left()
        except Exception as e:  # a probe that cannot run never blocks the push
            log.warning("behaviour check failed", extra={"error": f"{type(e).__name__}: {e}"[:200]})
            differs = ""
        if differs:
            parts.append(
                f"not pushed yet: {differs}\nMake these behave as they did before the upgrade "
                "(check_behaviour reruns the probes). If the guide says a new behaviour is "
                "intended, call git_push again: Warden holds the push only once."
            )
    return "\n\n".join(parts)


def hold_notice(left: list[tuple[str, str]]) -> str:
    lines = "\n".join(f"- {path}: {code.strip()[:160]}" for path, code in left)
    return (
        f"not pushed yet: the work order flagged these {len(left)} line(s) and they are "
        f"unchanged:\n{lines}\nCheck each against its guide section (the work order shows it; "
        "read_guide(n) has the full text). Fix the ones the new version breaks. If every remaining "
        "line is correct as it is, call git_push again: Warden holds the push only once."
    )


class Memory(BaseModel):
    """How much of its own history a job keeps in front of the model (D-58). The three go together:
    a longer history makes every request bigger, so the job needs more tokens in all."""

    history_tokens: int  # compaction starts above this
    max_context_tokens: int  # one request
    token_cap: int  # the whole job, at the starting step budget


class AgentTask(BaseModel):
    """Input of one agent job. Optional caps fall back to config."""

    goal: str
    rules: list[str] = Field(default_factory=list[str])
    purpose: Purpose = "dev"
    llm_policy: RoutePolicy = "prefer_gemini_with_groq_fallback"
    pinned: ProviderName | None = None
    # Dependency bump type of the PR being fixed; policy rules can test it.
    bump: Bump | None = None
    max_steps: int | None = None
    token_cap: int | None = None
    # Context manager overrides (the eval sets these per condition).
    context_mode: ContextMode | None = None
    compaction_threshold: int | None = None
    keep_raw_turns: int | None = None
    # D-58: used in place of compaction_threshold and the default caps, unless the repository's
    # policy allows the job fewer tokens than it needs (it would run out halfway).
    memory: Memory | None = None
    summarizer_instruction: str | None = None
    # Upgrade jobs (3.4): skip exact repeats of read-only calls while nothing changed, and nudge
    # once after STALL_TURNS turns without a file write. Off by default (evals, other jobs).
    progress_guard: bool = False
    # Advisor (D-28): provider for the review before the first open_pr; None means off.
    advisor: ProviderName | None = None
    # Work-order lines to check (D-36): (file, code). The first git_push is held once while any
    # of them is unchanged.
    flagged: list[tuple[str, str]] = Field(default_factory=list[tuple[str, str]])
    # Work-order checklist groups (D-37, `warden.upgrade.executor.Group` as data). When present,
    # Warden walks them one at a time before the agent loop (the item phase).
    groups: list[dict[str, Any]] = Field(default_factory=list[dict[str, Any]])
    # Behaviour snapshot (D-40): the job has one, so check_behaviour is offered and the first
    # git_push is held once while a probe still behaves differently from the old version.
    behaviour: bool = False
    # D-41: compaction counts only the history (the brief is fixed), under a ceiling.
    compact_history_only: bool = False
    # D-41: a job that must end in a working pull request. Near the step cap, if nothing is
    # pushed, Warden tells the agent to wrap up; finish(succeeded) is refused until a PR is
    # open, and open_pr itself only works once tests and CI pass on the pushed work.
    deliver: bool = False
    # D-42: where Warden delivers the last working state when the job ends without a PR.
    deliver_branch: str = ""
    deliver_title: str = ""
    deliver_pr: int = 0


class AgentResult(BaseModel):
    status: JobStatus
    reason: str | None = None
    steps: int
    tokens_used: int
    summary: str = ""
    compactions: list[CompactionRecord] = Field(default_factory=list[CompactionRecord])

    @property
    def display_status(self) -> str:
        """The job status as shown to people: `failed: <reason>` for failures."""
        return f"{self.status}: {self.reason}" if self.status == "failed" else self.status


class _Limits(BaseModel):
    max_steps: int
    token_cap: int
    max_context_tokens: int
    max_output_tokens: int
    tool_output_chars: int
    context_mode: ContextMode
    compaction_threshold: int
    keep_raw_turns: int
    summary_max_output_tokens: int
    # D-50 progress-based budget. Defaults keep jobs started before it on the fixed cap when DBOS
    # recovers them (their checkpointed limits lack these fields).
    step_grant: int = 0
    step_ceiling: int = 0  # 0: max_steps
    token_ceiling: int | None = None  # a policy's own budget.max_tokens stays a hard cap
    # Default keeps jobs started before 3.3 replayable (their checkpointed limits lack it).
    ci_wait_timeout_s: int = 1_800
    ci_start_grace_s: int = 180
    approval_timeout_s: int = 3 * 86_400


def _tightest(*caps: int | None) -> int:
    return min(c for c in caps if c is not None)


def _policy_source(backend: object, text: str | None) -> str:
    """Where the job's policy came from, for the job page: "none", a preset name the backend
    reports (upgrade jobs on a repo without .warden/policy.yaml), else a committed "file"."""
    if text is None:
        return "none"
    origin = getattr(backend, "policy_origin", None)
    return origin if isinstance(origin, str) else "file"


@DBOS.step()
def start_job_step(task: dict[str, Any], kind: str = "agent") -> dict[str, Any]:
    """Record the job, load its policy and resolve its limits, once. The result is checkpointed, so
    neither a config change nor an edited policy file can change a running job's rules or caps."""
    job_id = DBOS.workflow_id or ""
    record_job_started(job_id, kind)
    backend = get_backend(job_id)
    text = backend.policy_text()
    try:
        loaded = load_policy(text)
    except PolicyError as e:
        return {"policy_error": str(e)}
    record_policy_hash(job_id, loaded.hash, _policy_source(backend, text))
    s = get_settings()
    t = AgentTask.model_validate(task)
    budget = loaded.policy.budget
    memory = t.memory
    if memory and budget.max_tokens is not None and budget.max_tokens < memory.token_cap:
        log.info("policy token budget is below the long memory's", extra={"cap": budget.max_tokens})
        memory = None
    limits = _Limits(
        max_steps=_tightest(t.max_steps or s.agent_max_steps, budget.max_steps),
        token_cap=_tightest(
            t.token_cap or (memory.token_cap if memory else s.agent_job_token_cap),
            budget.max_tokens,
        ),
        # D-50: a task with its own step cap (tests, evals) or a policy budget stays fixed
        step_grant=0 if (t.max_steps or budget.max_steps) else s.agent_step_grant,
        step_ceiling=max(s.agent_step_ceiling, t.max_steps or s.agent_max_steps),
        token_ceiling=budget.max_tokens,
        max_context_tokens=memory.max_context_tokens if memory else s.job_max_context_tokens,
        max_output_tokens=s.agent_max_output_tokens,
        tool_output_chars=s.agent_tool_output_chars,
        context_mode=t.context_mode or s.context_mode,
        compaction_threshold=(
            memory.history_tokens
            if memory
            else t.compaction_threshold or s.context_compaction_threshold
        ),
        keep_raw_turns=(
            t.keep_raw_turns if t.keep_raw_turns is not None else s.context_keep_raw_turns
        ),
        summary_max_output_tokens=s.context_summary_max_output_tokens,
        ci_wait_timeout_s=s.ci_wait_timeout_s,
        ci_start_grace_s=s.ci_start_grace_s,
        approval_timeout_s=s.approval_timeout_s,
    )
    return {"limits": limits.model_dump(), "policy": loaded.policy.model_dump(mode="json")}


class _StepOut(BaseModel):
    result: ToolResult
    decision: Decision | None = None  # None when the call was malformed and never reached the gate


@DBOS.step()
def run_tool_step(
    step: int,
    index: int,
    call: dict[str, Any],
    output_chars: int,
    policy: dict[str, Any],
    bump: Bump | None,
    stats: dict[str, Any] | None = None,
    flagged: list[tuple[str, str]] | None = None,
    behaviour: bool = False,
    actor: Actor = "agent",
    deliver: bool = True,
) -> dict[str, Any]:
    """Validate, gate and (if allowed) execute one tool call, then audit it. With `flagged`
    (D-36), a git_push is held while any of those work-order lines is unchanged.

    Idempotent under re-runs: same idempotency key for the side effect, same key for the audit row.
    """
    job_id = DBOS.workflow_id or ""
    tc = ToolCall.model_validate(call)
    key = f"{job_id}:{step}:{index}"
    decision: Decision | None = None
    if stats:  # 3.6: the job page's running totals
        record_job_stats(job_id, stats)
    with bind_job_id(job_id):
        try:
            args = parse_args(tc.name, tc.arguments)
        except ToolArgsError as e:
            result = ToolResult(ok=False, output=str(e))
        else:
            backend = get_backend(job_id)
            ctx = GateContext(bump=bump, changed_files=backend.changed_files())
            decision = evaluate(Policy.model_validate(policy), tc.name, args.model_dump(), ctx)
            if decision.outcome == "deny":
                result = ToolResult(
                    ok=False,
                    output=f"denied by policy rule '{decision.rule_id}': {decision.reason}. "
                    "This call was not executed; choose an approach the policy allows.",
                )
            elif decision.outcome == "ask":
                result = ToolResult(
                    ok=False,
                    output=f"needs human approval (rule '{decision.rule_id}'): {decision.reason}",
                )
            elif tc.name == FINISH:
                fin = FinishArgs.model_validate(args.model_dump())
                if (
                    fin.status == "succeeded"
                    and deliver  # D-46: the plain arm may finish without a pull request
                    and isinstance(backend, Delivery)
                    and not backend.delivered()
                ):
                    pol = Policy.model_validate(policy)
                    if not pr_denied(pol, ctx):
                        result = ToolResult(ok=False, output=NOT_DELIVERED)
                    elif not backend.working():
                        result = ToolResult(ok=False, output=NOT_PROVEN)
                    else:  # D-47 amendment: no PR allowed here, and the pushed work is proven
                        result = ToolResult(ok=True, output="job finished")
                else:
                    result = ToolResult(ok=True, output="job finished")
            elif tc.name == RESOLVE_ITEM:
                result = ToolResult(ok=True, output="recorded")
            elif (
                tc.name == "git_push"
                and (flagged or behaviour)
                and (notice := push_hold(backend, [(f, c) for f, c in flagged or []], behaviour))
            ):
                result = ToolResult(ok=False, output=notice)
            else:
                result = _execute(backend, tc.name, args, key, stats)
        if len(result.output) > output_chars:
            cut = len(result.output) - output_chars
            result.output = result.output[:output_chars] + f"\n... [truncated {cut} characters]"
        write_audit(
            job_id=job_id,
            step=step,
            actor=actor,
            action=tc.name,
            args=tc.arguments,
            decision=decision.outcome if decision else None,
            rule_id=decision.rule_id if decision else None,
            result=("ok: " if result.ok else "error: ") + result.output[:200],
            call_key=key,
        )
        log.info(
            "tool call",
            extra={
                "step": step,
                "tool": tc.name,
                "ok": result.ok,
                "decision": decision.outcome if decision else None,
                "rule_id": decision.rule_id if decision else None,
                "replayed": result.replayed,
            },
        )
    return _StepOut(result=result, decision=decision).model_dump()


@DBOS.step()
def repeat_skipped_step(step: int, index: int, tool: str, first: int) -> None:
    """D-58: put a refused repeat on the timeline. Unrecorded, these were a fifth of all steps in
    the December runs and showed up only as gaps."""
    job_id = DBOS.workflow_id or ""
    write_audit(
        job_id=job_id,
        step=step,
        actor="system",
        action="repeat_skipped",
        args={"tool": tool},
        result=f"{tool}: same call as step {first}, nothing changed and its result is still shown",
        call_key=f"{job_id}:{step}:{index}:repeat",
    )
    log.info("repeat call not run", extra={"step": step, "tool": tool})


@DBOS.step()
def finish_job_step(result: dict[str, Any]) -> None:
    r = AgentResult.model_validate(result)
    job_id = DBOS.workflow_id or ""
    record_job_finished(job_id, r.status, r.reason)
    # Release the job's sandbox (D-07). Inside this existing step, so the workflow's step list is
    # unchanged (no WORKFLOW_VERSION bump). A failure here must not undo the recorded result.
    try:
        get_backend(job_id).close()
    except Exception:
        log.exception("could not release tool backend", extra={"job_id": job_id})


def _execute(
    backend: ToolBackend, name: str, args: BaseModel, key: str, stats: dict[str, Any] | None
) -> ToolResult:
    token = job_stats.set(JobStats.model_validate(stats) if stats else None)
    try:
        return backend.execute(name, args, key if TOOLS[name].side_effecting else None)
    finally:
        job_stats.reset(token)


# --- approvals (D-25) ---------------------------------------------------------------------------


def approval_topic(call_key: str) -> str:
    return f"approval:{call_key}"


class _Verdict(BaseModel):
    status: str  # approved | rejected | expired
    by: str | None = None
    note: str | None = None


@DBOS.step()
def open_approval_step(
    step: int,
    index: int,
    call: dict[str, Any],
    rule_id: str,
    reason: str,
    timeout_s: int = 0,
) -> None:
    job_id = DBOS.workflow_id or ""
    key = f"{job_id}:{step}:{index}"
    tc = ToolCall.model_validate(call)
    backend = get_backend(job_id)
    summary = approvals_db.summarize(tc.name, tc.arguments, backend.changed_files())
    approvals_db.open_approval(
        call_key=key,
        job_id=job_id,
        tool=tc.name,
        rule_id=rule_id,
        reason=reason,
        request=approvals_db.request_json(tc.arguments),
        summary=summary,
        timeout_s=timeout_s,
    )
    record_job_status(job_id, "waiting_approval")
    log.info("approval requested", extra={"job_id": job_id, "tool": tc.name, "rule_id": rule_id})
    if isinstance(backend, ApprovalNotifier):  # 3.6: tell the people who decide, once
        url = f"{get_settings().dashboard_origin.rstrip('/')}/jobs/{job_id}"
        try:
            backend.notify_approval(f"{key}:approval", f"{summary}. Rule {rule_id}: {reason}", url)
        except Exception:  # a failed comment must never stop the job from waiting
            log.exception("approval comment failed", extra={"job_id": job_id})


@DBOS.step()
def settle_approval_step(step: int, index: int) -> dict[str, Any]:
    """Read the decision from the row (expiring it if nobody decided) and audit it."""
    job_id = DBOS.workflow_id or ""
    key = f"{job_id}:{step}:{index}"
    row = approvals_db.settle(key)
    record_job_status(job_id, "running")
    who = row.decided_by or "timeout"
    write_audit(
        job_id=job_id,
        step=step,
        actor="human" if row.status in ("approved", "rejected") else "system",
        action="approval",
        args={"call_key": key},
        decision="allow" if row.status == "approved" else "deny",
        rule_id=row.rule_id,
        result=f"{row.status} by {who}" + (f": {row.note}" if row.note else ""),
        call_key=f"{key}:decision",
    )
    return _Verdict(status=row.status, by=row.decided_by, note=row.note).model_dump()


class _Restored(BaseModel):
    files: int = 0


@DBOS.step()
def restore_green_step() -> dict[str, Any]:
    """D-42: put the job's files back to the last state whose tests passed, unless a PR is
    already open, a person rejected this job's PR, or there is no such state. Returns how many
    files that state has (0: nothing)."""
    job_id = DBOS.workflow_id or ""
    backend = get_backend(job_id)
    if not isinstance(backend, GreenState) or (
        isinstance(backend, Delivery) and backend.delivered()
    ):
        return {"files": 0}
    if any(a.tool == "open_pr" and a.status != "approved" for a in approvals_db.for_job(job_id)):
        return {"files": 0}  # a person said no to this job's PR (or let it expire): that stands
    return {"files": backend.restore_green()}


@DBOS.step()
def run_approved_tool_step(
    step: int,
    index: int,
    call: dict[str, Any],
    output_chars: int,
    rule_id: str,
    stats: dict[str, Any],
    actor: Actor = "agent",
) -> dict[str, Any]:
    """Execute a call a person approved, with the same idempotency key as the original call."""
    job_id = DBOS.workflow_id or ""
    tc = ToolCall.model_validate(call)
    key = f"{job_id}:{step}:{index}"
    with bind_job_id(job_id):
        args = parse_args(tc.name, tc.arguments)
        result = _execute(get_backend(job_id), tc.name, args, key, stats)
        if len(result.output) > output_chars:
            result.output = result.output[:output_chars] + "\n... [truncated]"
        write_audit(
            job_id=job_id,
            step=step,
            actor=actor,
            action=tc.name,
            args=tc.arguments,
            decision="allow",
            rule_id=f"approved:{rule_id}"[:100],
            result=("ok: " if result.ok else "error: ") + result.output[:200],
            call_key=f"{key}:approved",
        )
    return result.model_dump()


# --- advisor (D-28) ------------------------------------------------------------------------------


# --- item phase (D-37) ---------------------------------------------------------------------------


@DBOS.step()
def group_view_step(group: dict[str, Any]) -> str:
    """The current lines around a group's items, read when its session starts."""
    backend = get_backend(DBOS.workflow_id or "")
    if not isinstance(backend, GroupView):
        return ""
    anchors: dict[str, list[tuple[str, int]]] = {}
    for item in Group.model_validate(group).items:
        anchors.setdefault(item.file, []).append((item.code, item.line))
    return backend.group_view(anchors)


@DBOS.step()
def group_check_step(step: int, key: str) -> str:
    """Warden's own check after an edit in the item phase: the tests, audited as a system action."""
    job_id = DBOS.workflow_id or ""
    out = get_backend(job_id).execute("run_tests", parse_args("run_tests", {}), None)
    write_audit(
        job_id=job_id,
        step=step,
        actor="system",
        action="item_check",
        args={"group": key},
        result=out.output[:500],
        call_key=f"{job_id}:{step}:item_check",
    )
    return out.output


@DBOS.step()
def record_group_step(step: int, outcome: dict[str, Any]) -> None:
    job_id = DBOS.workflow_id or ""
    o = GroupOutcome.model_validate(outcome)
    write_audit(
        job_id=job_id,
        step=step,
        actor="system",
        action="item_group",
        args={"group": o.key},
        result=f"{o.status} after {o.turns} turn(s): {o.title}"
        + (f" ({o.reason})" if o.reason else ""),
        call_key=f"{job_id}:{o.key}:item_group",
    )


@DBOS.step()
def review_diff_step() -> str:
    backend = get_backend(DBOS.workflow_id or "")
    return backend.review_diff() if isinstance(backend, DiffSource) else ""


@DBOS.step()
def record_advisor_step(step: int, key: str, kind: str, text: str) -> None:
    job_id = DBOS.workflow_id or ""
    write_audit(
        job_id=job_id,
        step=step,
        actor="system",
        action=kind,
        args={},
        result=text[:500],
        call_key=f"{job_id}:{key}:{kind}",
    )


def _advisor_review(task: AgentTask, step: int, index: int) -> str | None:
    """Review feedback for the agent, or None to let open_pr continue (OK, no diff, or the
    advisor failed: it is a helper, never a gate)."""
    diff = review_diff_step()
    if not diff or task.advisor is None:
        return None
    try:
        response = call_llm(
            review_request(task.rules, diff),
            purpose=task.purpose,
            policy="pinned_model",
            pinned=task.advisor,
        )
    except Exception as e:  # LLM layer errors arrive re-raised from the child workflow
        log.warning("advisor review failed", extra={"error": f"{type(e).__name__}: {e}"[:200]})
        return None
    ok, details = review_verdict(response.text)
    record_advisor_step(
        step, f"{step}:{index}", "advisor_review", ("OK" if ok else "PROBLEMS\n") + details
    )
    return None if ok else review_feedback(details)


@DBOS.step()
def ci_lookup_step(sha: str) -> dict[str, Any] | None:
    """After a CI wait times out, read the commit's CI result from the forge, if the backend can."""
    job_id = DBOS.workflow_id or ""
    backend = get_backend(job_id)
    if not isinstance(backend, CiLookup):
        return None
    try:
        return backend.ci_conclusion(sha)
    except Exception:
        log.exception("CI lookup failed", extra={"job_id": job_id, "sha": sha})
        return None


@DBOS.step()
def record_ci_result_step(step: int, index: int, sha: str, text: str) -> None:
    """Audit the CI result a wait_for_ci call received (the wait itself is a durable recv)."""
    job_id = DBOS.workflow_id or ""
    write_audit(
        job_id=job_id,
        step=step,
        actor="system",
        action="ci_result",
        args={"sha": sha},
        result=text[:200],
        call_key=f"{job_id}:{step}:{index}:ci",
    )


@DBOS.workflow()
def agent_workflow(task_json: dict[str, Any]) -> dict[str, Any]:
    return run_agent_job(task_json)


def run_agent_job(task_json: dict[str, Any], kind: str = "agent") -> dict[str, Any]:
    """The whole agent job. Called from a workflow (this module's or the upgrade workflow), so the
    job ID is the calling workflow's ID."""
    task = AgentTask.model_validate(task_json)
    started = start_job_step(task_json, kind)
    with bind_job_id(DBOS.workflow_id or ""):
        if "policy_error" in started:
            result = AgentResult(
                status="failed",
                reason=f"invalid policy: {started['policy_error']}",
                steps=0,
                tokens_used=0,
            )
        else:
            limits = _Limits.model_validate(started["limits"])
            result = _run(task, limits, started["policy"])
        log.info(
            "agent job finished",
            extra={"status": result.display_status, "steps": result.steps},
        )
    finish_job_step(result.model_dump())
    return result.model_dump()


def _run(task: AgentTask, limits: _Limits, policy: dict[str, Any]) -> AgentResult:
    tokens = 0
    requests = 0
    seen: dict[str, int] = {}  # progress guard: read-only call signature -> step it ran at
    where: dict[str, int] = {}  # D-58: the same signature -> its result's place in the history
    reviewed = False  # advisor review (D-28): once per job, on the first open_pr
    held = False  # flagged-lines hold (D-36): once per job, on the first git_push
    idle_turns = 0  # progress guard: turns since the last successful write_file
    compactions: list[CompactionRecord] = []

    def end(
        status: JobStatus, step: int, reason: str | None = None, summary: str = ""
    ) -> AgentResult:
        return AgentResult(
            status=status,
            reason=reason,
            steps=step,
            tokens_used=tokens,
            summary=summary,
            compactions=compactions,
        )

    def llm(request: LLMRequest) -> LLMResponse:
        nonlocal tokens, requests
        requests += 1
        response = call_llm(
            request,
            purpose=task.purpose,
            policy=task.llm_policy,
            pinned=task.pinned,
            max_context_tokens=limits.max_context_tokens,
        )
        tokens += response.usage.total_tokens
        return response

    token_cap = {"now": limits.token_cap}  # D-50: raised with the step budget

    def over_cap(request: LLMRequest) -> str | None:
        needed = heuristic_input_tokens(request) + request.max_output_tokens
        cap = token_cap["now"]
        if tokens + needed > cap:
            return f"next call needs ~{needed} tokens; {tokens} of {cap} already used"
        return None

    # --- item phase (D-37): Warden walks the work order, one group per short session ---------
    step = 0
    groups = by_value([Group.model_validate(g) for g in task.groups])[:MAX_GROUPS]
    baseline = baseline_errors(groups)
    item_limit = max(0, limits.max_steps - CLEANUP_RESERVE)
    item_system = Message(role="system", content=INSTRUCTIONS + render_rules(task.rules))
    item_tools = tool_specs(ITEM_TOOLS)
    last_report = ""  # the latest test report: errors an earlier group fixed are not redone

    def run_group(group: Group) -> GroupOutcome | AgentResult:
        nonlocal step, last_report

        def outcome(status: Status, turns: int, reason: str, tried: list[str]) -> GroupOutcome:
            return GroupOutcome(
                key=group.key,
                title=group.title,
                status=status,
                turns=turns,
                reason=reason[:200],
                tried=tried,
            )

        left = (
            remaining_errors(group, last_report, baseline) if last_report else initial_errors(group)
        )
        if group.error_files and group.only_errors and not left:
            return outcome("resolved", 0, "an earlier group's edit cleared these errors", [])
        tried: list[str] = []
        view = group_view_step(group.model_dump())
        messages = [item_system, Message(role="user", content=group_prompt(group, view, tried))]
        turns = turn_limit(group)
        for turn in range(1, turns + 1):
            if step >= item_limit:
                return outcome("unresolved", turn - 1, "item phase budget used", tried)
            step += 1
            request = LLMRequest(
                messages=list(messages),
                tools=item_tools,
                max_output_tokens=limits.max_output_tokens,
            )
            if (why := over_cap(request)) is not None:
                return end("budget_exhausted", step - 1, why)
            try:
                response = llm(request)
            except Exception as e:  # LLM layer errors arrive re-raised from the child workflow
                return end("failed", step - 1, f"llm error: {type(e).__name__}: {e}"[:300])
            messages.append(
                Message(role="assistant", content=response.text, tool_calls=response.tool_calls)
            )
            if not response.tool_calls:
                messages.append(
                    Message(
                        role="user",
                        content="Reply with tool calls: replace_in_file to edit, resolve_item "
                        "when the group is finished.",
                    )
                )
                continue
            wrote: list[str] = []
            resolved: ResolveItemArgs | None = None
            stats = JobStats(steps=step, llm_requests=requests, tokens=tokens).model_dump()
            for index, call in enumerate(response.tool_calls):
                if call.name not in ITEM_TOOLS:
                    note = (
                        f"error: {call.name} is not available while fixing a work-order group; "
                        f"use {', '.join(sorted(ITEM_TOOLS))}"
                    )
                    messages.append(
                        Message(role="tool", content=note, tool_call_id=call.id, name=call.name)
                    )
                    continue
                out = _StepOut.model_validate(
                    run_tool_step(
                        step,
                        index,
                        call.model_dump(mode="json"),
                        limits.tool_output_chars,
                        policy,
                        task.bump,
                        stats,
                    )
                ).result
                if call.name == RESOLVE_ITEM and out.ok:
                    resolved = ResolveItemArgs.model_validate(call.arguments)
                if call.name in FILE_WRITE_TOOLS and out.ok:
                    wrote.append(str(call.arguments.get("path", "")))
                messages.append(
                    Message(
                        role="tool",
                        content=out.output if out.ok else f"error: {out.output}",
                        tool_call_id=call.id,
                        name=call.name,
                    )
                )
            if wrote:
                last_report = group_check_step(step, group.key)
                left = remaining_errors(group, last_report, baseline)
                if left:
                    files = ", ".join(sorted(set(wrote)))
                    tried.append(f"turn {turn}: edited {files}; still failing: {left[0][:160]}")
                elif group.error_files and group.only_errors:
                    return outcome("resolved", turn, "errors gone", tried)
                messages.append(Message(role="user", content=check_note(last_report, left)))
            if resolved is not None:
                if resolved.status == "give_up":
                    return outcome("unresolved", turn, resolved.reason, tried)
                if left:
                    remain = "\n".join(f"- {e[:200]}" for e in left)
                    messages.append(
                        Message(role="user", content=f"Not resolved yet; these remain:\n{remain}")
                    )
                    continue
                done: Status = "resolved" if resolved.status == "done" else "no_change"
                return outcome(done, turn, resolved.reason, tried)
        return outcome("unresolved", turns, "turn limit", tried)

    outcomes: list[GroupOutcome] = []
    for group in groups:
        if step >= item_limit:
            result: GroupOutcome | AgentResult = GroupOutcome(
                key=group.key, title=group.title, status="skipped", reason="item phase budget used"
            )
        else:
            result = run_group(group)
        if isinstance(result, AgentResult):
            return result
        record_group_step(step, result.model_dump())
        outcomes.append(result)
    flagged = unresolved_flagged(task.flagged, groups, outcomes) if outcomes else task.flagged
    items_done = items_line(outcomes)

    ctx = ContextManager(
        mode=limits.context_mode,
        goal=task.goal + outcome_summary(outcomes, groups),
        rules=task.rules,
        tools=tool_specs(behaviour=task.behaviour),
        threshold=limits.compaction_threshold,
        keep_raw_turns=limits.keep_raw_turns,
        summary_max_output_tokens=limits.summary_max_output_tokens,
        summarizer_instruction=task.summarizer_instruction,
        history_threshold=task.compact_history_only,
        ceiling=(
            request_ceiling(limits.max_context_tokens, limits.max_output_tokens)
            if task.compact_history_only
            else None
        ),
    )

    def perform(
        step: int,
        index: int,
        call_json: dict[str, Any],
        stats: dict[str, Any],
        hold: list[tuple[str, str]] | None = None,
        check: bool = False,
        actor: Actor = "agent",
    ) -> ToolResult:
        """One tool call through the gate, a person's approval and the CI wait (the agent's
        calls and Warden's own wrap-up, D-42, take the same path)."""
        step_out = _StepOut.model_validate(
            run_tool_step(
                step,
                index,
                call_json,
                limits.tool_output_chars,
                policy,
                task.bump,
                stats,
                hold,
                check,
                actor,
                task.deliver,
            )
        )
        out, decision = step_out.result, step_out.decision
        if decision is not None and decision.outcome == "ask":
            # Durable wait for a person (D-25). The row decides; the message only wakes us.
            open_approval_step(
                step,
                index,
                call_json,
                decision.rule_id,
                decision.reason,
                limits.approval_timeout_s,
            )
            topic = approval_topic(f"{DBOS.workflow_id}:{step}:{index}")
            DBOS.recv(topic, limits.approval_timeout_s)
            verdict = _Verdict.model_validate(settle_approval_step(step, index))
            if verdict.status == "approved":
                out = ToolResult.model_validate(
                    run_approved_tool_step(
                        step,
                        index,
                        call_json,
                        limits.tool_output_chars,
                        decision.rule_id,
                        stats,
                        actor,
                    )
                )
            else:
                who = verdict.by or "nobody (the approval timed out)"
                why = f": {verdict.note}" if verdict.note else ""
                out = ToolResult(
                    ok=False,
                    output=f"{call_json['name']} was {verdict.status} by {who}{why}. "
                    "It was not executed.",
                )
        if out.ok and out.wait_for:
            # Durable wait for the check_suite webhook (3.3). Survives restarts; a result
            # that arrived before this point is already buffered for the workflow.
            topic = ci_topic(out.wait_for)
            grace = min(limits.ci_start_grace_s, limits.ci_wait_timeout_s)
            message = DBOS.recv(topic, grace)
            if message is None:  # no result yet: does a CI run exist at all? (3.4)
                message = ci_lookup_step(out.wait_for)
                if message is None:
                    message = {"no_ci": True, "sha": out.wait_for}
                elif message.get("pending"):
                    message = DBOS.recv(topic, limits.ci_wait_timeout_s - grace)
                    if message is None:  # the webhook may have been lost (D-24)
                        message = ci_lookup_step(out.wait_for)
            text = describe_ci(
                out.wait_for,
                str(as_dict(message).get("repo", "")),
                message,
                limits.ci_wait_timeout_s,
            )
            record_ci_result_step(step, index, out.wait_for, text)
            out = ToolResult(ok=True, output=text)
        return out

    def wrap_up(status: JobStatus, step: int, reason: str) -> AgentResult:
        """D-42: a delivery job ending without a PR: Warden restores the last state whose tests
        passed, checks it, pushes it, waits for CI and, if CI passes, opens the PR (the usual
        policy and approval apply). Otherwise the job ends as it would have."""
        if not task.deliver or not task.deliver_branch:
            return end(status, step, reason)
        restored = _Restored.model_validate(restore_green_step())
        if not restored.files:
            return end(status, step, reason)
        n = step
        stats = JobStats(steps=step, llm_requests=requests, tokens=tokens).model_dump()

        def call(name: str, **args: object) -> ToolResult:
            nonlocal n
            n += 1
            return perform(
                n, 0, {"id": f"warden-{n}", "name": name, "arguments": args}, stats, actor="system"
            )

        why = f"{reason}; Warden delivered the last working state"
        if not call("run_tests").output.startswith("PASSED"):
            return end(status, n, f"{reason}; the last working state no longer passes")
        if not call("git_push", branch=task.deliver_branch).ok:
            return end(status, n, f"{reason}; pushing the last working state failed")
        ci = call("wait_for_ci", branch=task.deliver_branch).output
        if not (ci.startswith("CI success") or "runs CI on pull requests only" in ci):
            return end(status, n, f"{reason}; CI did not pass on the last working state")
        summary = (
            f"The agent did not finish ({reason}). Warden restored the job's last working state "
            f"(the files when the tests last passed: {restored.files} files), checked the tests "
            "again, pushed it and CI passed."
        )
        pr = call("open_pr", branch=task.deliver_branch, title=task.deliver_title, body=summary)
        if not pr.ok and pr.output.startswith("denied by policy"):  # D-47 amendment: eval repo
            return end("succeeded", n, None, f"{why}: pushed, CI passed (the policy opens no PR)")
        if not pr.ok:
            return end(status, n, f"{reason}; open_pr: {pr.output[:200]}")
        if task.deliver_pr:
            call("post_comment", pr_number=task.deliver_pr, body=f"Warden: {pr.output}")
        return end("succeeded", n, None, f"{why}. {pr.output}")

    pushed = False
    # D-50: the budget starts at max_steps and grows by step_grant each time run_tests beats every
    # earlier result in the job, up to step_ceiling; the token cap grows in proportion.
    budget = limits.max_steps
    ceiling = max(limits.step_ceiling, limits.max_steps)
    best: tuple[int, int] | None = None
    last_progress: tuple[int, int] | None = None  # D-51: the latest run_tests result
    edits = EditHistory()  # D-51: edits that bring back replaced text
    noticed = False
    while step < budget:  # `step` continues from the item phase, if it ran
        step += 1
        if task.deliver and not pushed and not noticed and budget - step + 1 == DELIVERY_RESERVE:
            ctx.append(Message(role="user", content=delivery_notice(DELIVERY_RESERVE)))
            held = True  # no push hold from here: the last steps go to finishing
            noticed = True
        pending = ctx.pending_compaction()
        if pending is not None:
            if (why := over_cap(pending.request)) is not None:
                return wrap_up("budget_exhausted", step - 1, why)
            before = tokens
            try:
                summary = llm(pending.request)
            except Exception as e:  # LLM layer errors arrive re-raised from the child workflow
                return wrap_up(
                    "failed", step - 1, f"summarizer error: {type(e).__name__}: {e}"[:300]
                )
            record = ctx.apply(pending, summary.text, step=step, summary_tokens=tokens - before)
            compactions.append(record)
            log.info("context compaction", extra=record.model_dump())

        request = ctx.request(limits.max_output_tokens)
        if (why := over_cap(request)) is not None:
            return wrap_up("budget_exhausted", step - 1, why)
        try:
            response = llm(request)
        except Exception as e:  # LLM layer errors arrive re-raised from the child workflow
            return wrap_up("failed", step - 1, f"llm error: {type(e).__name__}: {e}"[:300])
        ctx.append(Message(role="assistant", content=response.text, tool_calls=response.tool_calls))
        if not response.tool_calls:
            ctx.append(Message(role="user", content=NUDGE))
            continue
        wrote = False
        for index, call in enumerate(response.tool_calls):
            sig = _signature(call) if task.progress_guard else None
            # D-58: refuse a repeat only while its result is still in front of the model. After a
            # compaction the text is gone, and a file must be seen to be edited.
            if sig is not None and sig in seen and ctx.in_view(where[sig]):
                repeat_skipped_step(step, index, call.name, seen[sig])
                ctx.append(
                    Message(
                        role="tool",
                        content=f"error: {repeat_notice(call.name, seen[sig])}",
                        tool_call_id=call.id,
                        name=call.name,
                    )
                )
                continue
            if task.advisor and call.name == "open_pr" and not reviewed:
                reviewed = True
                feedback = _advisor_review(task, step, index)
                if feedback is not None:
                    ctx.append(
                        Message(
                            role="tool",
                            content=f"error: {feedback}",
                            tool_call_id=call.id,
                            name=call.name,
                        )
                    )
                    continue
            stats = JobStats(
                steps=step, llm_requests=requests, tokens=tokens, items=items_done
            ).model_dump()
            call_json = call.model_dump(mode="json")
            hold: list[tuple[str, str]] | None = None
            check = False
            if call.name == "git_push" and not held and (flagged or task.behaviour):
                held, hold, check = True, flagged or None, task.behaviour
            out = perform(step, index, call_json, stats, hold, check)
            revisit: str | None = None
            if task.progress_guard:
                if call.name in FILE_WRITE_TOOLS and out.ok:
                    wrote = True
                    forget_after_write(seen, call)
                    # D-51: an edit that brings back text an earlier edit replaced
                    revisit = edits.record(call.name, call.arguments, step, last_progress)
                elif sig is not None:
                    seen[sig] = step
            if call.name == "git_push" and out.ok:
                pushed = True
            if call.name == "run_tests" and out.ok and (now := run_progress(out.output)):
                last_progress = now
                if best is not None and now < best and budget < ceiling:
                    # D-50: better than every earlier run: this job is getting somewhere
                    grown = min(ceiling, budget + limits.step_grant)
                    token_cap["now"] = _tightest(
                        limits.token_cap * grown // limits.max_steps, limits.token_ceiling
                    )
                    log.info(
                        "step budget extended",
                        extra={"step": step, "from": budget, "to": grown, "progress": now},
                    )
                    budget = grown
                best = now if best is None else min(best, now)
            if call.name == FINISH and out.ok:
                fin = FinishArgs.model_validate(call.arguments)
                if fin.status != "succeeded":
                    return wrap_up("failed", step, f"agent gave up: {fin.summary}")
                return end(fin.status, step, None, fin.summary)
            content = out.output if out.ok else f"error: {out.output}"
            ctx.append(
                Message(
                    role="tool",
                    content=f"{content}\n{revisit}" if revisit else content,
                    tool_call_id=call.id,
                    name=call.name,
                )
            )
            if sig is not None:
                where[sig] = len(ctx.history) - 1
        if task.progress_guard:
            idle_turns = 0 if wrote else idle_turns + 1
            # D-51: again every STALL_TURNS idle turns, not once per stall (live jira runs made
            # 14 and 22 lookups after a single reminder, then gave up without an edit)
            if idle_turns and idle_turns % STALL_TURNS == 0:
                ctx.append(Message(role="user", content=STALL_NUDGE.format(turns=idle_turns)))
    grew = (
        f" (grown from {limits.max_steps} while tests improved)"
        if budget > limits.max_steps
        else ""
    )
    return wrap_up("failed", budget, f"step cap of {budget} reached{grew}")
