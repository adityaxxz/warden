"""The agent loop as a DBOS workflow (D-05: plain Python, DBOS owns the state).

Each turn: build the request, check the job's token cap, call the LLM through `call_llm` (a durable
child workflow: ledger, quota waits, fallback, cassettes), then run each requested tool as a DBOS
step. A completed step is checkpointed, so after a crash the workflow replays its result instead of
running the tool again. If the crash lands after the tool ran but before the checkpoint, the step
re-runs with the same idempotency key, and the backend returns the first result without repeating
the side effect. The audit row uses the same key, so it is written once too.

The policy gate (2.2) goes between parsing a tool call and executing it, inside `run_tool_step`.
"""

import logging
from typing import Any, Literal

from dbos import DBOS
from pydantic import BaseModel, Field

from warden.agent.prompt import NUDGE, initial_messages
from warden.config import get_settings
from warden.db.jobs import record_job_finished, record_job_started
from warden.llm.queue import call_llm
from warden.llm.router import Policy
from warden.llm.tokens import heuristic_input_tokens
from warden.llm.types import LLMRequest, Message, ProviderName, Purpose, ToolCall
from warden.observability.audit import write_audit
from warden.observability.logging import bind_job_id
from warden.tools.base import ToolResult, get_backend
from warden.tools.specs import FINISH, TOOLS, FinishArgs, ToolArgsError, parse_args, tool_specs

log = logging.getLogger(__name__)

JobStatus = Literal["succeeded", "failed", "blocked", "budget_exhausted"]


class AgentTask(BaseModel):
    """Input of one agent job. Optional caps fall back to config."""

    goal: str
    rules: list[str] = Field(default_factory=list[str])
    purpose: Purpose = "dev"
    policy: Policy = "prefer_gemini_with_groq_fallback"
    pinned: ProviderName | None = None
    max_steps: int | None = None
    token_cap: int | None = None


class AgentResult(BaseModel):
    status: JobStatus
    reason: str | None = None
    steps: int
    tokens_used: int
    summary: str = ""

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


@DBOS.step()
def start_job_step(task: dict[str, Any]) -> dict[str, Any]:
    """Record the job and resolve its limits once, so a config change during recovery
    cannot change a running job's caps."""
    job_id = DBOS.workflow_id or ""
    record_job_started(job_id, "agent")
    s = get_settings()
    t = AgentTask.model_validate(task)
    return _Limits(
        max_steps=t.max_steps or s.agent_max_steps,
        token_cap=t.token_cap or s.agent_job_token_cap,
        max_context_tokens=s.job_max_context_tokens,
        max_output_tokens=s.agent_max_output_tokens,
        tool_output_chars=s.agent_tool_output_chars,
    ).model_dump()


@DBOS.step()
def run_tool_step(step: int, index: int, call: dict[str, Any], output_chars: int) -> dict[str, Any]:
    """Validate and execute one tool call, then audit it. Idempotent under re-runs."""
    job_id = DBOS.workflow_id or ""
    tc = ToolCall.model_validate(call)
    key = f"{job_id}:{step}:{index}"
    with bind_job_id(job_id):
        try:
            args = parse_args(tc.name, tc.arguments)
        except ToolArgsError as e:
            result = ToolResult(ok=False, output=str(e))
        else:
            if tc.name == FINISH:
                result = ToolResult(ok=True, output="job finished")
            else:
                result = get_backend(job_id).execute(
                    tc.name, args, key if TOOLS[tc.name].side_effecting else None
                )
        if len(result.output) > output_chars:
            cut = len(result.output) - output_chars
            result.output = result.output[:output_chars] + f"\n... [truncated {cut} characters]"
        write_audit(
            job_id=job_id,
            step=step,
            actor="agent",
            action=tc.name,
            args=tc.arguments,
            result=("ok: " if result.ok else "error: ") + result.output[:200],
            call_key=key,
        )
        log.info(
            "tool call",
            extra={"step": step, "tool": tc.name, "ok": result.ok, "replayed": result.replayed},
        )
    return result.model_dump()


@DBOS.step()
def finish_job_step(result: dict[str, Any]) -> None:
    r = AgentResult.model_validate(result)
    record_job_finished(DBOS.workflow_id or "", r.status, r.reason)


@DBOS.workflow()
def agent_workflow(task_json: dict[str, Any]) -> dict[str, Any]:
    task = AgentTask.model_validate(task_json)
    limits = _Limits.model_validate(start_job_step(task_json))
    with bind_job_id(DBOS.workflow_id or ""):
        result = _run(task, limits)
        log.info(
            "agent job finished",
            extra={"status": result.display_status, "steps": result.steps},
        )
    finish_job_step(result.model_dump())
    return result.model_dump()


def _run(task: AgentTask, limits: _Limits) -> AgentResult:
    messages = initial_messages(task.goal, task.rules)
    specs = tool_specs()
    tokens = 0

    def end(
        status: JobStatus, step: int, reason: str | None = None, summary: str = ""
    ) -> AgentResult:
        return AgentResult(
            status=status, reason=reason, steps=step, tokens_used=tokens, summary=summary
        )

    for step in range(1, limits.max_steps + 1):
        request = LLMRequest(
            messages=messages, tools=specs, max_output_tokens=limits.max_output_tokens
        )
        needed = heuristic_input_tokens(request) + limits.max_output_tokens
        if tokens + needed > limits.token_cap:
            return end(
                "budget_exhausted",
                step - 1,
                f"next call needs ~{needed} tokens; {tokens} of {limits.token_cap} already used",
            )
        try:
            response = call_llm(
                request,
                purpose=task.purpose,
                policy=task.policy,
                pinned=task.pinned,
                max_context_tokens=limits.max_context_tokens,
            )
        except Exception as e:  # LLM layer errors arrive re-raised from the child workflow
            return end("failed", step - 1, f"llm error: {type(e).__name__}: {e}"[:300])
        tokens += response.usage.total_tokens
        messages.append(
            Message(role="assistant", content=response.text, tool_calls=response.tool_calls)
        )
        if not response.tool_calls:
            messages.append(Message(role="user", content=NUDGE))
            continue
        for index, call in enumerate(response.tool_calls):
            out = ToolResult.model_validate(
                run_tool_step(step, index, call.model_dump(mode="json"), limits.tool_output_chars)
            )
            if call.name == FINISH and out.ok:
                fin = FinishArgs.model_validate(call.arguments)
                reason = None if fin.status == "succeeded" else f"agent gave up: {fin.summary}"
                return end(fin.status, step, reason, fin.summary)
            messages.append(
                Message(
                    role="tool",
                    content=out.output if out.ok else f"error: {out.output}",
                    tool_call_id=call.id,
                    name=call.name,
                )
            )
    return end("failed", limits.max_steps, f"step cap of {limits.max_steps} reached")
