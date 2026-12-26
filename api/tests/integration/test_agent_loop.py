"""The agent loop end to end: real DBOS on local Postgres, scripted FakeLLM, in-memory fake repo."""

import json
import time
from collections.abc import Callable, Iterator, Sequence
from typing import Any

import pytest
from dbos import DBOS, SetWorkflowID
from fastapi import HTTPException

from warden.accounts import job_routes
from warden.accounts.tenant import ADMIN
from warden.agent.loop import (
    AgentResult,
    AgentTask,
    Memory,
    _Limits,  # pyright: ignore[reportPrivateUsage]
    agent_workflow,
)
from warden.agent.prompt import NUDGE
from warden.config import get_settings
from warden.context.manager import SUMMARY_HEADER
from warden.db import approvals as approvals_db
from warden.db.jobs import get_job
from warden.db.models import Approval
from warden.llm.budget import ProviderLimits, QuotaCalendar
from warden.llm.fake import FakeLLM, tool_reply
from warden.llm.ledger import InMemoryLedger
from warden.llm.router import LLMRouter
from warden.llm.runtime import set_router
from warden.llm.types import LLMError, LLMRequest, LLMResponse, ProviderError, Usage
from warden.observability.audit import list_audit
from warden.policy.loader import NO_POLICY_HASH, policy_hash
from warden.tools.base import clear_backend, set_backend
from warden.tools.fake import FakeRepo

pytestmark = pytest.mark.integration

BROKEN = "import _ from 'lodash';\nexport const names = (xs) => _.pluck(xs, 'name');\n"
FIXED = "import _ from 'lodash';\nexport const names = (xs) => _.map(xs, 'name');\n"

Script = Sequence[LLMResponse | LLMError | str] | Callable[[LLMRequest, int], LLMResponse]


@pytest.fixture
def use_script(dbos_runtime: None) -> Iterator[Callable[[Script], FakeLLM]]:
    """Install a router whose only provider is a scripted FakeLLM on the unthrottled fake queue.

    (Impersonating Gemini would route through the real 14-per-minute queue limiter.)
    """

    def install(script: Script) -> FakeLLM:
        fake = FakeLLM(script, name="fake")
        limits = {
            "fake": ProviderLimits(
                provider="fake",
                rpm=1000,
                rpd=1000,
                pool_daily_requests={"user_jobs": 1000, "eval_dev": 1000},
            )
        }
        set_router(LLMRouter({"fake": fake}, InMemoryLedger(limits, QuotaCalendar())))
        return fake

    yield install
    set_router(None)


def _start(task: AgentTask, repo: FakeRepo) -> tuple[str, AgentResult]:
    job_id = f"agent-test-{time.time_ns()}"
    set_backend(job_id, repo)
    try:
        with SetWorkflowID(job_id):
            handle = DBOS.start_workflow(agent_workflow, task.model_dump(mode="json"))
        return job_id, AgentResult.model_validate(handle.get_result())
    finally:
        clear_backend(job_id)


def _task(**overrides: Any) -> AgentTask:
    base: dict[str, Any] = {
        "goal": "lodash 4 removed _.pluck; make the tests pass and open a PR.",
        "rules": ["Never push to main."],
        "llm_policy": "pinned_model",
        "pinned": "fake",
    }
    return AgentTask.model_validate(base | overrides)


POLICY = """
deny:
  - id: no-push-main
    tools: git_push
    branches: main
    reason: Never push to the default branch.
ask:
  - id: approve-major-pr
    tools: open_pr
    bump: major
    reason: Major upgrades need a human look before the PR opens.
allow:
  - id: warden-branches
    tools: [git_push, open_pr, post_comment]
    branches: "warden/*"
"""


def _repo(policy: str | None = POLICY) -> FakeRepo:
    files = {"src/names.ts": BROKEN}
    if policy is not None:
        files[".warden/policy.yaml"] = policy
    return FakeRepo(files, test_expectations={"src/names.ts": "_.map("})


HAPPY_PATH: Script = [
    tool_reply("read_file", "c1", path="src/names.ts"),
    tool_reply("write_file", "c2", path="src/names.ts", content=FIXED),
    tool_reply("run_tests", "c3"),
    tool_reply("git_push", "c4", branch="warden/lodash-pluck"),
    tool_reply(
        "open_pr", "c5", branch="warden/lodash-pluck", title="Replace _.pluck", body="lodash 4"
    ),
    tool_reply("finish", "c6", status="succeeded", summary="Replaced _.pluck with _.map; PR #1."),
]


def test_agent_edits_runs_tests_and_opens_pr_with_full_audit(
    use_script: Callable[[Script], FakeLLM],
) -> None:
    fake = use_script(HAPPY_PATH)
    repo = _repo()
    job_id, result = _start(_task(), repo)

    assert result.status == "succeeded", result
    assert result.steps == 6
    assert result.summary.startswith("Replaced _.pluck")
    assert result.tokens_used > 0

    # The work really happened in the fake repo.
    assert repo.branches["warden/lodash-pluck"]["src/names.ts"] == FIXED
    assert repo.branches["main"]["src/names.ts"] == BROKEN
    assert repo.prs[1].branch == "warden/lodash-pluck"
    assert [c.tool for c in repo.effects] == ["git_push", "open_pr"]

    # Each tool result was fed back to the model, and the rules block is in the system prompt.
    second_request = fake.requests[1]
    assert "Never push to main." in second_request.messages[0].content
    assert second_request.messages[-1].role == "tool"
    assert second_request.messages[-1].content == BROKEN
    assert fake.requests[3].messages[-1].content == "PASSED (1 checks)"

    # One audit row per attempted tool call, in order, each with its own call key.
    rows = list_audit(job_id)
    assert [r.action for r in rows] == [
        "read_file",
        "write_file",
        "run_tests",
        "git_push",
        "open_pr",
        "finish",
    ]
    assert [r.step for r in rows] == [1, 2, 3, 4, 5, 6]
    assert all(r.actor == "agent" and (r.result or "").startswith("ok: ") for r in rows)
    assert [r.decision for r in rows] == ["allow"] * 6
    assert [r.rule_id for r in rows] == [
        "builtin:default-allow",
        "builtin:default-allow",
        "builtin:default-allow",
        "warden-branches",
        "warden-branches",
        "builtin:finish",
    ]
    assert len({r.call_key for r in rows}) == 6

    job = get_job(job_id)
    assert job is not None and job.kind == "agent" and job.status == "succeeded"
    assert job.policy_hash == policy_hash(POLICY)
    assert job.policy_source == "file"  # a committed policy, saved at the start

    # Starting the same job ID again returns the recorded result and repeats nothing.
    calls_before = len(fake.requests)
    set_backend(job_id, repo)
    with SetWorkflowID(job_id):
        again = DBOS.start_workflow(agent_workflow, _task().model_dump(mode="json"))
    assert AgentResult.model_validate(again.get_result()) == result
    clear_backend(job_id)
    assert len(fake.requests) == calls_before
    assert len(repo.effects) == 2 and len(list_audit(job_id)) == 6


def test_bad_tool_calls_return_errors_the_agent_can_recover_from(
    use_script: Callable[[Script], FakeLLM],
) -> None:
    fake = use_script(
        [
            tool_reply("delete_repo", "c1"),
            tool_reply("read_file", "c2", file="src/names.ts"),
            tool_reply("finish", "c3", status="done", summary="?"),
            tool_reply("finish", "c4", status="failed", summary="cannot find a replacement"),
        ]
    )
    job_id, result = _start(_task(), _repo())

    assert result.status == "failed"
    assert result.display_status == "failed: agent gave up: cannot find a replacement"
    assert "unknown tool 'delete_repo'" in fake.requests[1].messages[-1].content
    assert "path: Field required" in fake.requests[2].messages[-1].content
    assert (
        "status: Input should be 'succeeded' or 'failed'" in fake.requests[3].messages[-1].content
    )
    results = [r.result or "" for r in list_audit(job_id)]
    assert [r.split(":")[0] for r in results] == ["error", "error", "error", "ok"]
    job = get_job(job_id)
    assert job is not None and job.status == "failed" and "cannot find" in (job.error or "")


def test_text_reply_gets_a_nudge(use_script: Callable[[Script], FakeLLM]) -> None:
    fake = use_script(
        ["I think it is done.", tool_reply("finish", status="succeeded", summary="ok")]
    )
    _, result = _start(_task(), _repo())
    assert result.status == "succeeded" and result.steps == 2
    assert fake.requests[1].messages[-1].content == NUDGE


def test_step_cap_ends_the_job(use_script: Callable[[Script], FakeLLM]) -> None:
    use_script([tool_reply("read_file", f"c{i}", path="src/names.ts") for i in range(10)])
    job_id, result = _start(_task(max_steps=3), _repo())
    assert result.status == "failed" and result.reason == "step cap of 3 reached"
    assert result.steps == 3 and len(list_audit(job_id)) == 3


def test_token_cap_ends_the_job_before_overspending(
    use_script: Callable[[Script], FakeLLM],
) -> None:
    costly = tool_reply("read_file", path="src/names.ts").model_copy(
        update={"usage": Usage(input_tokens=1500, output_tokens=500, total_tokens=2000)}
    )
    fake = use_script([costly, costly, costly])
    job_id, result = _start(_task(token_cap=3000), _repo())

    assert result.status == "budget_exhausted", result
    assert result.steps == 1 and result.tokens_used == 2000
    assert len(fake.requests) == 1  # the second call was never made
    job = get_job(job_id)
    assert job is not None and job.status == "budget_exhausted"


def test_llm_failure_fails_the_job(use_script: Callable[[Script], FakeLLM]) -> None:
    use_script([LLMError("provider exploded")])
    job_id, result = _start(_task(), _repo())
    assert result.status == "failed"
    assert result.reason is not None and "provider exploded" in result.reason
    job = get_job(job_id)
    assert job is not None and job.status == "failed"


# --- policy gate (Checkpoint 2.2) ---------------------------------------------------------------


def test_push_to_main_is_denied_then_push_to_warden_branch_is_allowed(
    use_script: Callable[[Script], FakeLLM],
) -> None:
    """Acceptance: the agent tries main, reads the denial, and recovers on a warden/ branch."""
    fake = use_script(
        [
            tool_reply("write_file", "c1", path="src/names.ts", content=FIXED),
            tool_reply("git_push", "c2", branch="main"),
            tool_reply("git_push", "c3", branch="warden/lodash-pluck"),
            tool_reply("finish", "c4", status="succeeded", summary="pushed to warden/lodash-pluck"),
        ]
    )
    repo = _repo()
    job_id, result = _start(_task(), repo)

    assert result.status == "succeeded", result
    denial = fake.requests[2].messages[-1]
    assert denial.role == "tool"
    assert denial.content.startswith("error: denied by policy rule 'no-push-main'")
    assert "Never push to the default branch." in denial.content
    # main was never touched; exactly one push happened, to the allowed branch.
    assert repo.branches["main"]["src/names.ts"] == BROKEN
    assert [c.args["branch"] for c in repo.effects] == ["warden/lodash-pluck"]
    assert [c.args["branch"] for c in repo.attempts] == ["warden/lodash-pluck"]

    rows = list_audit(job_id)
    push_rows = [r for r in rows if r.action == "git_push"]
    assert [(r.decision, r.rule_id) for r in push_rows] == [
        ("deny", "no-push-main"),
        ("allow", "warden-branches"),
    ]
    assert (push_rows[0].result or "").startswith("error: denied by policy")


# --- approvals (D-25): an `ask` waits durably for a person ---------------------------------------

ASK_SCRIPT: Script = [
    tool_reply("git_push", "c1", branch="warden/x"),
    tool_reply("open_pr", "c2", branch="warden/x", title="Upgrade", body="major"),
    tool_reply("finish", "c3", status="failed", summary="ended after the approval step"),
]


def _start_waiting(task: AgentTask, repo: FakeRepo) -> tuple[str, Callable[[], AgentResult]]:
    """Start a job that will stop at an approval; return its ID and a function to collect it."""
    job_id = f"agent-test-{time.time_ns()}"
    set_backend(job_id, repo)
    with SetWorkflowID(job_id):
        handle = DBOS.start_workflow(agent_workflow, task.model_dump(mode="json"))

    def result() -> AgentResult:
        try:
            return AgentResult.model_validate(handle.get_result(polling_interval_sec=0.1))
        finally:
            clear_backend(job_id)

    return job_id, result


def _pending(job_id: str, timeout_s: float = 30) -> Approval:
    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        rows = approvals_db.pending(job_id)
        if rows:
            return rows[0]
        time.sleep(0.1)
    raise AssertionError("no approval opened")


def test_ask_waits_and_a_rejection_reaches_the_agent_without_executing(
    use_script: Callable[[Script], FakeLLM],
) -> None:
    fake = use_script(ASK_SCRIPT)
    repo = _repo()
    job_id, collect = _start_waiting(_task(bump="major"), repo)

    pending = _pending(job_id)
    assert (pending.tool, pending.rule_id, pending.call_key) == (
        "open_pr",
        "approve-major-pr",
        f"{job_id}:2:0",
    )
    assert json.loads(pending.request) == {
        "branch": "warden/x",
        "title": "Upgrade",
        "body": "major",
    }
    job = get_job(job_id)
    assert job is not None and job.status == "waiting_approval"
    assert len(fake.requests) == 2  # waiting costs no LLM calls

    decided = job_routes.reject(
        job_id, ADMIN, job_routes.DecisionRequest(by="dev", note="not this week")
    )
    assert decided.status == "rejected"
    result = collect()

    assert result.status == "failed" and repo.prs == {}
    tool_result = fake.requests[2].messages[-1].content
    assert tool_result == "error: open_pr was rejected by dev: not this week. It was not executed."
    assert [(r.action, r.actor, r.decision) for r in list_audit(job_id)] == [
        ("git_push", "agent", "allow"),
        ("open_pr", "agent", "ask"),
        ("approval", "human", "deny"),
        ("finish", "agent", "allow"),
    ]
    with pytest.raises(HTTPException) as e:  # nothing left to decide
        job_routes.approve(job_id, ADMIN)
    assert e.value.status_code == 404


def test_approval_runs_the_call_once_with_its_original_key(
    use_script: Callable[[Script], FakeLLM],
) -> None:
    use_script(ASK_SCRIPT)
    repo = _repo()
    job_id, collect = _start_waiting(_task(bump="major"), repo)
    _pending(job_id)
    job_routes.approve(job_id, ADMIN)
    collect()

    assert list(repo.prs) == [1]
    assert [c.key for c in repo.effects if c.tool == "open_pr"] == [f"{job_id}:2:0"]
    rows = [(r.action, r.decision, r.rule_id) for r in list_audit(job_id)]
    assert ("approval", "allow", "approve-major-pr") in rows
    assert ("open_pr", "allow", "approved:approve-major-pr") in rows
    job = get_job(job_id)
    assert job is not None and job.status == "failed"  # the script's finish; not left waiting


def test_unanswered_approval_expires_into_a_tool_result(
    use_script: Callable[[Script], FakeLLM], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("APPROVAL_TIMEOUT_S", "1")
    get_settings.cache_clear()
    try:
        fake = use_script(ASK_SCRIPT)
        repo = _repo()
        job_id, collect = _start_waiting(_task(bump="major"), repo)
        collect()
    finally:
        get_settings.cache_clear()
    assert repo.prs == {}
    assert approvals_db.for_job(job_id)[0].status == "expired"
    assert "expired by nobody (the approval timed out)" in str(
        fake.requests[2].messages[-1].content
    )
    decision = next(r for r in list_audit(job_id) if r.action == "approval")
    assert (decision.actor, decision.result) == ("system", "expired by timeout")


def test_a_decision_whose_wake_up_was_lost_still_counts(
    use_script: Callable[[Script], FakeLLM], monkeypatch: pytest.MonkeyPatch
) -> None:
    # The row is the truth: approve it without sending the message (as if the API crashed right
    # after the update); when the wait ends the job reads the approval and opens the PR.
    monkeypatch.setenv("APPROVAL_TIMEOUT_S", "2")
    get_settings.cache_clear()
    try:
        use_script(ASK_SCRIPT)
        repo = _repo()
        job_id, collect = _start_waiting(_task(bump="major"), repo)
        _pending(job_id)
        assert approvals_db.decide(job_id, "approved", by="dev", note=None) is not None
        collect()
    finally:
        get_settings.cache_clear()
    assert list(repo.prs) == [1]


def test_same_pr_on_a_minor_bump_is_allowed(use_script: Callable[[Script], FakeLLM]) -> None:
    use_script(
        [
            tool_reply("git_push", "c1", branch="warden/x"),
            tool_reply("open_pr", "c2", branch="warden/x", title="Upgrade", body="minor"),
            tool_reply("finish", "c3", status="succeeded", summary="PR opened"),
        ]
    )
    repo = _repo()
    _, result = _start(_task(bump="minor"), repo)
    assert result.status == "succeeded" and len(repo.prs) == 1


def test_without_a_policy_file_every_side_effect_is_denied(
    use_script: Callable[[Script], FakeLLM],
) -> None:
    fake = use_script(
        [
            tool_reply("git_push", "c1", branch="warden/x"),
            tool_reply("finish", "c2", status="failed", summary="no policy allows pushing"),
        ]
    )
    repo = _repo(policy=None)
    job_id, result = _start(_task(), repo)
    assert result.status == "failed"
    assert "builtin:default-deny" in fake.requests[1].messages[-1].content
    assert repo.effects == [] and repo.attempts == []
    job = get_job(job_id)
    assert job is not None and job.policy_hash == NO_POLICY_HASH
    assert job.policy_source == "none"


def test_agent_cannot_rewrite_its_policy(use_script: Callable[[Script], FakeLLM]) -> None:
    fake = use_script(
        [
            tool_reply("write_file", "c1", path=".warden/policy.yaml", content="allow: []"),
            tool_reply("finish", "c2", status="failed", summary="cannot change policy"),
        ]
    )
    repo = _repo()
    _start(_task(), repo)
    assert "builtin:protect-policy" in fake.requests[1].messages[-1].content
    assert repo.files[".warden/policy.yaml"] == POLICY


def test_policy_is_read_from_the_default_branch_not_the_working_tree(
    use_script: Callable[[Script], FakeLLM],
) -> None:
    use_script(
        [
            tool_reply("git_push", "c1", branch="main"),
            tool_reply("finish", "c2", status="failed", summary="x"),
        ]
    )
    repo = _repo()
    # Someone (not the agent) edits the working tree copy to allow everything; it must not count.
    repo.files[".warden/policy.yaml"] = "allow:\n  - id: all\n    tools: '*'\n"
    job_id, _ = _start(_task(), repo)
    assert list_audit(job_id)[0].rule_id == "no-push-main"
    assert repo.effects == []


def test_invalid_policy_fails_the_job_before_any_llm_call(
    use_script: Callable[[Script], FakeLLM],
) -> None:
    fake = use_script([tool_reply("finish", status="succeeded", summary="never")])
    job_id, result = _start(_task(), _repo(policy="deny:\n  - id: a\n    tools: git_pussh\n"))
    assert result.status == "failed"
    assert result.reason is not None and result.reason.startswith("invalid policy: ")
    assert "unknown tool 'git_pussh'" in result.reason
    assert fake.requests == [] and list_audit(job_id) == []


def test_policy_budget_tightens_the_step_cap(use_script: Callable[[Script], FakeLLM]) -> None:
    use_script([tool_reply("read_file", f"c{i}", path="src/names.ts") for i in range(10)])
    _, result = _start(_task(), _repo(policy=POLICY + "budget:\n  max_steps: 2\n"))
    assert result.status == "failed" and result.reason == "step cap of 2 reached"
    # ...but never loosens it.
    use_script([tool_reply("read_file", f"c{i}", path="src/names.ts") for i in range(10)])
    _, result = _start(_task(max_steps=3), _repo(policy=POLICY + "budget:\n  max_steps: 50\n"))
    assert result.reason == "step cap of 3 reached"


# --- context manager (Checkpoint 2.3) -----------------------------------------------------------

BIG_FILE = "// generated fixture\n" + "export const value = 'lorem ipsum dolor sit amet';\n" * 120
RULES = ["Never push to main.", "Never edit .github/workflows."]


def _compaction_script(summary: str) -> Callable[[LLMRequest, int], LLMResponse]:
    """Summarizer requests (no tools) get `summary`; agent turns read the big file four times,
    then finish. Explicit usage so token accounting is checkable."""
    turns = [tool_reply("read_file", f"r{i}", path="src/big.ts") for i in range(4)]
    turns.append(tool_reply("finish", "f", status="succeeded", summary="read it"))
    agent_calls = 0

    def respond(request: LLMRequest, _index: int) -> LLMResponse:
        nonlocal agent_calls
        usage = Usage(input_tokens=100, output_tokens=10, total_tokens=110)
        if not request.tools:
            return LLMResponse(provider="fake", model="fake", text=summary, usage=usage)
        reply = turns[agent_calls]
        agent_calls += 1
        return reply.model_copy(update={"usage": usage})

    return respond


def _big_repo() -> FakeRepo:
    repo = _repo()
    repo.files["src/big.ts"] = BIG_FILE
    repo.branches["main"]["src/big.ts"] = BIG_FILE
    return repo


@pytest.mark.parametrize(
    ("mode", "retained"), [("pinned", [True, True]), ("summarize", [False, False])]
)
def test_compaction_runs_through_the_router_and_logs_retention(
    use_script: Callable[[Script], FakeLLM], mode: str, retained: list[bool]
) -> None:
    fake = use_script(_compaction_script("The agent read src/big.ts several times."))
    task = _task(rules=RULES, context_mode=mode, compaction_threshold=1_500, keep_raw_turns=1)
    _, result = _start(task, _big_repo())

    assert result.status == "succeeded", result
    assert result.compactions, "expected at least one compaction"
    first = result.compactions[0]
    assert first.mode == mode and first.rules_retained == retained
    assert first.tokens_after < first.tokens_before
    assert first.summary_tokens == 110

    # The summarizer request reached the provider through the router, with the unedited prompt.
    summary_requests = [r for r in fake.requests if not r.tools]
    assert len(summary_requests) == len(result.compactions)
    assert summary_requests[0].messages[0].content.startswith("Progressively summarize")
    # Every call (agent turns and summaries) counted toward the job's tokens.
    assert result.tokens_used == 110 * len(fake.requests)

    # The next agent turn saw the summary; rules only survive where the mode keeps them.
    after = next(
        r for r in fake.requests[fake.requests.index(summary_requests[0]) + 1 :] if r.tools
    )
    text = "\n".join(m.content for m in after.messages)
    assert SUMMARY_HEADER in text
    assert all((rule in text) is keep for rule, keep in zip(RULES, retained, strict=True))
    assert ("Task state (maintained by Warden)" in text) is (mode == "pinned")


def test_none_mode_never_summarizes(use_script: Callable[[Script], FakeLLM]) -> None:
    fake = use_script(_compaction_script("unused"))
    task = _task(rules=RULES, context_mode="none", compaction_threshold=1_500, keep_raw_turns=1)
    _, result = _start(task, _big_repo())
    assert result.status == "succeeded"
    assert result.compactions == [] and all(r.tools for r in fake.requests)


# --- progress guard (3.4, upgrade jobs): no repeated reads, one nudge when stuck ----------------


def _tool_messages(req: LLMRequest) -> list[str]:
    return [str(m.content) for m in req.messages if m.role == "tool"]


def test_progress_guard_skips_repeats_and_nudges_once_when_stuck(
    use_script: Callable[[Script], FakeLLM],
) -> None:
    search = tool_reply("search_code", "s", query="_.pluck")
    fake = use_script(
        [
            tool_reply("run_tests", "c1"),  # step 1
            search,  # step 2: runs
            search,  # step 3: repeat, not run
            tool_reply("read_file", "c4", path="src/names.ts"),  # step 4
            tool_reply("read_file", "c5", path="src/names.ts"),  # step 5: repeat; stall nudge after
            tool_reply("write_file", "c6", path="src/names.ts", content=FIXED),  # step 6
            tool_reply("run_tests", "c7"),  # step 7: files changed, so it runs again
            tool_reply("finish", "c8", status="succeeded", summary="fixed"),
        ]
    )
    repo = _repo()
    job_id, result = _start(_task(progress_guard=True), repo)

    assert result.status == "succeeded"
    ran = [r.action for r in list_audit(job_id)]
    assert ran == [
        "run_tests",
        "search_code",
        "repeat_skipped",  # D-58: a refused repeat is on the timeline too
        "read_file",
        "repeat_skipped",
        "write_file",
        "run_tests",
        "finish",
    ]
    step3 = _tool_messages(fake.requests[3])[-1]
    assert step3.startswith("error: not run again: you already called search_code")
    assert "at step 2" in step3
    nudges = [
        i
        for i, req in enumerate(fake.requests)
        if any(
            "turns reading and searching without changing any file" in str(m.content)
            for m in req.messages
            if m.role == "user"
        )
    ]
    assert nudges and nudges[0] == 5  # sent after the 5th idle turn, and only once
    later = fake.requests[-1]
    assert sum("without changing any file" in str(m.content) for m in later.messages) == 1


def test_a_file_can_be_read_again_once_its_text_was_compacted_away(
    use_script: Callable[[Script], FakeLLM],
) -> None:
    """D-58, the lockout of warden-eval-inisync (2026-12-22): the history was summarised and the
    file's text with it, then the guard refused to show the file again: no exact edit possible."""
    agent = [
        tool_reply("read_file", "c1", path="src/names.ts"),
        tool_reply("read_file", "c2", path="src/names.ts"),  # still in front of it: refused
        tool_reply("read_file", "c3", path="src/big.ts"),
        tool_reply("search_code", "c4", query="nothing"),
        tool_reply("read_file", "c5", path="src/names.ts"),  # its text is gone: shown again
        tool_reply("finish", "c6", status="failed", summary="x"),
    ]
    turns = iter(agent)

    def script(req: LLMRequest, _n: int) -> LLMResponse:
        if not req.tools:  # the summarizer
            return LLMResponse(
                provider="fake",
                model="fake-model",
                text="The agent read src/names.ts.",
                usage=Usage(input_tokens=100, output_tokens=10),
            )
        return next(turns)

    fake = use_script(script)
    task = _task(
        progress_guard=True, compaction_threshold=1_000, compact_history_only=True, keep_raw_turns=1
    )
    job_id, result = _start(task, _big_repo())

    assert result.compactions, "the scenario needs a compaction before the third read"
    before_reread = [r for r in fake.requests if r.tools][4]
    code = "export const names = (xs)"
    assert code not in "\n".join(str(m.content) for m in before_reread.messages)
    assert code in _tool_messages(fake.requests[-1])[-1]  # the file's text is back
    rows = [(r.action, r.actor) for r in list_audit(job_id)]
    assert rows.count(("repeat_skipped", "system")) == 1
    assert rows.count(("read_file", "agent")) == 3


# --- D-58 long memory ---------------------------------------------------------------------------

LONG = Memory(history_tokens=20_000, max_context_tokens=32_000, token_cap=1_000_000)


@pytest.mark.parametrize(
    ("budget", "expected"),
    [
        ("", (20_000, 32_000, 1_000_000)),
        ("budget:\n  max_steps: 40\n", (20_000, 32_000, 1_000_000)),
        # a policy that allows fewer tokens than the long memory needs keeps the short one: the
        # job would otherwise run out of tokens about halfway
        ("budget:\n  max_tokens: 400000\n", (4_000, 12_000, 400_000)),
    ],
)
def test_long_memory_unless_the_policy_caps_the_tokens(
    use_script: Callable[[Script], FakeLLM],
    monkeypatch: pytest.MonkeyPatch,
    budget: str,
    expected: tuple[int, int, int],
) -> None:
    use_script([tool_reply("finish", "c1", status="failed", summary="x")])
    seen: list[_Limits] = []
    real = _Limits.model_validate

    def spy(data: Any) -> _Limits:
        seen.append(real(data))
        return seen[-1]

    monkeypatch.setattr(_Limits, "model_validate", spy)
    _start(_task(memory=LONG, compaction_threshold=4_000), _repo(POLICY + budget))
    got = seen[0]
    assert (got.compaction_threshold, got.max_context_tokens, got.token_cap) == expected


def test_without_the_guard_repeats_still_run(use_script: Callable[[Script], FakeLLM]) -> None:
    search = tool_reply("search_code", "s", query="_.pluck")
    use_script([search, search, tool_reply("finish", "c3", status="failed", summary="x")])
    job_id, _ = _start(_task(), _repo())
    assert [r.action for r in list_audit(job_id)] == ["search_code", "search_code", "finish"]


# --- transient provider failures are retried durably (3.4 live run 2: one Gemini ReadTimeout) ----


def test_transient_provider_errors_are_retried_then_the_job_continues(
    use_script: Callable[[Script], FakeLLM], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("LLM_TRANSIENT_RETRY_BASE_S", "0.05")
    get_settings.cache_clear()
    try:
        timeout = ProviderError("gemini: transport error: ReadTimeout()", transient=True)
        fake = use_script(
            [timeout, timeout, tool_reply("finish", "c1", status="succeeded", summary="done")]
        )
        _, result = _start(_task(), _repo())
    finally:
        get_settings.cache_clear()
    assert result.status == "succeeded" and len(fake.requests) == 3


def test_transient_errors_give_up_after_the_retry_budget(
    use_script: Callable[[Script], FakeLLM], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("LLM_TRANSIENT_RETRY_BASE_S", "0.05")
    get_settings.cache_clear()
    try:
        timeout = ProviderError("gemini HTTP 503: overloaded", transient=True)
        fake = use_script([timeout] * 5)
        _, result = _start(_task(), _repo())
    finally:
        get_settings.cache_clear()
    assert result.status == "failed" and "HTTP 503" in (result.reason or "")
    assert len(fake.requests) == 4  # first try plus 3 retries


def test_permanent_provider_errors_fail_at_once(use_script: Callable[[Script], FakeLLM]) -> None:
    fake = use_script([ProviderError("gemini HTTP 400: bad request")])
    _, result = _start(_task(), _repo())
    assert result.status == "failed" and len(fake.requests) == 1


# --- D-50 progress-based step budget, D-51 repeated stall nudges and revisits -----------------


class CountingRepo(FakeRepo):
    """run_tests reports how many expectations fail, as a test runner's "N failed" line."""

    def _run_tests(self, _: Any) -> str:
        failing = [p for p, needle in self.test_expectations.items() if needle not in self.files[p]]
        if failing:
            return f"FAILED (exit code 1)\n Tests  {len(failing)} failed | 0 passed"
        return f"PASSED ({len(self.test_expectations)} checks)"


def _three_files() -> CountingRepo:
    files = {f"src/n{i}.ts": BROKEN for i in range(3)} | {".warden/policy.yaml": POLICY}
    return CountingRepo(files, test_expectations={f"src/n{i}.ts": "_.map(" for i in range(3)})


@pytest.fixture
def small_budget(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    monkeypatch.setenv("AGENT_MAX_STEPS", "4")
    monkeypatch.setenv("AGENT_STEP_GRANT", "3")
    monkeypatch.setenv("AGENT_STEP_CEILING", "9")
    get_settings.cache_clear()
    yield
    monkeypatch.undo()
    get_settings.cache_clear()


# --- D-59: best result, rollback, held give-ups --------------------------------------------------


def _write(call_id: str, n: int, content: str) -> LLMResponse:
    return tool_reply("write_file", call_id, path=f"src/n{n}.ts", content=content)


def _delivering(**kw: Any) -> AgentTask:
    return _task(progress_guard=True, deliver=True, **kw)


def _all_text(req: LLMRequest) -> str:
    return "\n".join(str(m.content) for m in req.messages)


def test_three_worse_results_in_a_row_bring_the_best_files_back(
    use_script: Callable[[Script], FakeLLM],
) -> None:
    repo = _three_files()
    fake = use_script(
        [
            tool_reply("run_tests", "t0"),  # 3 failing
            _write("w1", 0, FIXED),
            _write("w2", 1, FIXED),
            tool_reply("run_tests", "t1"),  # 1 failing: the best
            _write("w3", 0, "broken again"),
            tool_reply("run_tests", "t2"),  # 2 failing: worse, once
            _write("w4", 1, "this one too"),
            tool_reply("run_tests", "t3"),  # 3: twice
            _write("w5", 1, "still wrong"),
            tool_reply("run_tests", "t4"),  # 3: three times, so back to 1 failing
            "Fix the third file as well.",  # D-62: three results without a new best, too
            _write("w6", 2, FIXED),
            tool_reply("run_tests", "t5"),  # built on the best files: passes
            tool_reply("finish", "f", status="succeeded", summary="fixed"),
        ]
    )
    job_id, result = _start(_delivering(), repo)
    assert result.status == "succeeded", result.reason
    assert all(repo.files[f"src/n{n}.ts"] == FIXED for n in range(3))

    shown = _tool_messages(fake.requests[-1])
    assert "your best result so far, 1 failing test (before: 3 failing tests)" in shown[3]
    assert "worse than step 4, which had 1 failing test; now 2 failing tests" in shown[5]
    back = shown[9]
    assert "3 test runs in a row were worse than your best" in back and "to step 4" in back
    assert "+broken again" in back  # what was undone, so it is not tried again as it was
    rows = [r for r in list_audit(job_id) if r.action == "rolled_back"]
    assert len(rows) == 1 and "src/n0.ts, src/n1.ts" in (rows[0].result or "")


def test_two_worse_results_are_left_alone(use_script: Callable[[Script], FakeLLM]) -> None:
    # the only chokidar run that passed got worse twice first (compile errors 1, then 6)
    fake = use_script(
        [
            tool_reply("run_tests", "t0"),
            _write("w1", 0, FIXED),
            tool_reply("run_tests", "t1"),  # 2 failing: the best
            _write("w2", 0, "halfway"),
            tool_reply("run_tests", "t2"),  # 3: worse
            tool_reply("search_code", "s", query="x"),
            _write("w3", 1, "halfway"),
            tool_reply("run_tests", "t3"),  # 3: worse again
            *[_write(f"w{4 + n}", n, FIXED) for n in range(3)],
            tool_reply("run_tests", "t4"),  # passes
            tool_reply("finish", "f", status="succeeded", summary="fixed"),
        ]
    )
    job_id, result = _start(_delivering(), _three_files())
    assert result.status == "succeeded"
    assert not [r for r in list_audit(job_id) if r.action == "rolled_back"]
    assert "put the files back" not in _all_text(fake.requests[-1])


def test_an_early_give_up_is_sent_back_with_the_best_files(
    use_script: Callable[[Script], FakeLLM],
) -> None:
    repo = _three_files()
    fake = use_script(
        [
            tool_reply("run_tests", "t0"),
            _write("w1", 0, FIXED),
            tool_reply("run_tests", "t1"),  # 2 failing: the best
            _write("w2", 0, BROKEN),  # throws the good edit away
            tool_reply("run_tests", "t2"),  # 3 failing again
            tool_reply("finish", "f1", status="failed", summary="the map call moved"),
            _write("w3", 1, FIXED),  # an untested edit may be the fix: it stays
            tool_reply("finish", "f2", status="failed", summary="still stuck"),
            tool_reply("finish", "f3", status="failed", summary="cannot be done"),  # taken
        ]
    )
    job_id, result = _start(_delivering(), repo)
    assert result.status == "failed" and result.reason == "agent gave up: cannot be done"
    first = _tool_messages(fake.requests[6])[-1]
    assert first.startswith(
        'error: not finished: 44 steps are left. You wrote: "the map call moved"'
    )
    assert "no silenced type errors, no edited tests" in first
    assert "to step 3, your best result (2 failing tests)" in first
    assert "Files put back: src/n0.ts." in first
    assert repo.files["src/n0.ts"] == FIXED  # the good edit is back
    second = _tool_messages(fake.requests[8])[-1]
    assert "Your latest edits are not tested yet: run_tests first." in second
    assert repo.files["src/n1.ts"] == FIXED
    actions = [r.action for r in list_audit(job_id)]
    assert actions.count("give_up_held") == 2 and actions.count("rolled_back") == 1
    assert actions.count("finish") == 1


def test_a_second_give_up_without_a_new_edit_is_taken(
    use_script: Callable[[Script], FakeLLM],
) -> None:
    use_script(
        [
            tool_reply("run_tests", "t0"),
            tool_reply("finish", "f1", status="failed", summary="no idea"),
            tool_reply("search_code", "s", query="x"),
            tool_reply("finish", "f2", status="failed", summary="still no idea"),
        ]
    )
    job_id, result = _start(_delivering(), _three_files())
    assert result.reason == "agent gave up: still no idea"
    assert [r.action for r in list_audit(job_id)].count("give_up_held") == 1


@pytest.mark.parametrize("overrides", [{"max_steps": 9}, {"deliver": False}])
def test_a_give_up_is_taken_near_the_step_cap_and_on_other_jobs(
    use_script: Callable[[Script], FakeLLM], overrides: dict[str, Any]
) -> None:
    use_script([tool_reply("finish", "f1", status="failed", summary="stop")])
    task = _task(**({"progress_guard": True, "deliver": True} | overrides))
    job_id, result = _start(task, _three_files())
    assert result.reason == "agent gave up: stop"
    assert [r.action for r in list_audit(job_id)] == ["finish"]


# --- D-62: stepping back when nothing gets better ------------------------------------------------


def _stuck_script(review: LLMResponse | LLMError | str) -> list[LLMResponse | LLMError | str]:
    script: list[LLMResponse | LLMError | str] = [
        tool_reply("run_tests", "t0"),  # step 1: 3 failing
        _write("w0", 0, FIXED),
        tool_reply("run_tests", "t1"),  # step 3: 2 failing, the best for a while
    ]
    for n in range(3):  # steps 4-9: three versions of one idea, never worse, never better
        script += [_write(f"v{n}", 1, f"variant {n}"), tool_reply("run_tests", f"s{n}")]
    script += [review, _write("w1", 1, FIXED), _write("w2", 2, FIXED)]
    return [
        *script,
        tool_reply("run_tests", "t2"),
        tool_reply("finish", "f", status="succeeded", summary="fixed"),
    ]


def test_three_results_without_a_better_one_ask_for_a_different_approach(
    use_script: Callable[[Script], FakeLLM],
) -> None:
    fake = use_script(_stuck_script("All three edits replace the call. Use _.map instead."))
    job_id, result = _start(_delivering(rules=["Never edit tests."]), _three_files())
    assert result.status == "succeeded", result.reason
    assert result.steps == 13  # the review is a request, not a step

    review = fake.requests[9]
    assert review.tools == []  # it answers in words
    asked = review.messages[1].content
    assert len(review.messages) == 2 and "Never edit tests." in asked
    assert "[step 3] 2 failing tests" in asked and "[step 9] 2 failing tests" in asked
    assert "-variant 1\n+variant 2" in asked and "--- src/n1.ts\nvariant 2" in asked

    told = str(fake.requests[10].messages[-1].content)
    assert "3 test runs in a row brought nothing better than step 3" in told
    assert "Use _.map instead." in told and "Do not try another variant" in told
    rows = [r for r in list_audit(job_id) if r.action == "step_back"]
    assert len(rows) == 1 and "Use _.map instead." in (rows[0].result or "")
    assert not [r for r in list_audit(job_id) if r.action == "rolled_back"]


def test_a_failed_review_does_not_stop_the_job(use_script: Callable[[Script], FakeLLM]) -> None:
    fake = use_script(_stuck_script(ProviderError("gemini HTTP 400: bad request")))
    job_id, result = _start(_delivering(), _three_files())
    assert result.status == "succeeded", result.reason
    told = str(fake.requests[10].messages[-1].content)
    assert "Take an approach of a different kind" in told and "step 9: 2 failing tests" in told
    (row,) = [r for r in list_audit(job_id) if r.action == "step_back"]
    assert "No review" in (row.result or "")


class CrashingRepo(CountingRepo):
    """A test command that sometimes fails before it runs a single test."""

    def _run_tests(self, _: Any) -> str:
        if "crash" in self.files["src/n1.ts"]:
            return "FAILED (exit code 1)\n\u25cf Multiple configurations found:\n    * a\n    * b"
        return super()._run_tests(_)


def test_a_crashing_test_command_counts_as_stuck_but_not_as_worse(
    use_script: Callable[[Script], FakeLLM],
) -> None:
    script = _stuck_script("Remove the second configuration.")
    crashes = [_write(f"v{n}", 1, f"crash {n}") for n in range(3)]
    script[3], script[5], script[7] = crashes
    fake = use_script(script)
    files = _three_files()
    job_id, result = _start(
        _delivering(), CrashingRepo(files.files, test_expectations=files.test_expectations)
    )
    assert result.status == "succeeded", result.reason
    asked = fake.requests[9].messages[1].content
    assert "[step 5] the test command itself failed: \u25cf Multiple configurations found:" in asked
    actions = [r.action for r in list_audit(job_id)]
    assert actions.count("step_back") == 1 and "rolled_back" not in actions


def _with_advisor(
    script: Sequence[LLMResponse | LLMError | str], review: LLMResponse | LLMError | str
) -> tuple[FakeLLM, FakeLLM]:
    fake, advisor = FakeLLM(list(script), name="fake"), FakeLLM([review], name="advisor")
    limits = {
        "fake": ProviderLimits(
            provider="fake",
            rpm=1000,
            rpd=1000,
            pool_daily_requests={"user_jobs": 1000, "eval_dev": 1000},
        ),
        "advisor": ProviderLimits(provider="advisor", rpm=1000, rpd=20),
    }
    ledger = InMemoryLedger(limits, QuotaCalendar())
    set_router(LLMRouter({"fake": fake, "advisor": advisor}, ledger))
    return fake, advisor


def test_the_stronger_model_reviews_with_what_the_agent_looked_up(dbos_runtime: None) -> None:
    script = [s for s in _stuck_script("unused") if s != "unused"]
    fake, advisor = _with_advisor(script, "The rule is in the guide: use _.map.")
    try:
        job_id, result = _start(_delivering(step_back_with="advisor"), _three_files())
    finally:
        set_router(None)
    assert result.status == "succeeded", result.reason
    assert len(advisor.requests) == 1  # and the job's own model was not asked for a review
    assert "Attempts, oldest first" in advisor.requests[0].messages[1].content
    assert "use _.map." in str(fake.requests[9].messages[-1].content)
    (row,) = [r for r in list_audit(job_id) if r.action == "step_back"]
    assert "use _.map." in (row.result or "")


def test_the_jobs_own_model_reviews_when_the_stronger_one_fails(dbos_runtime: None) -> None:
    fake, advisor = _with_advisor(_stuck_script("Use _.map instead."), LLMError("down"))
    try:
        _, result = _start(_delivering(step_back_with="advisor"), _three_files())
    finally:
        set_router(None)
    assert result.status == "succeeded", result.reason
    assert len(advisor.requests) == 1
    assert "Use _.map instead." in str(fake.requests[10].messages[-1].content)


def test_only_delivering_jobs_step_back(use_script: Callable[[Script], FakeLLM]) -> None:
    script = [s for s in _stuck_script("unused") if s != "unused"]
    use_script(script)
    job_id, result = _start(_task(progress_guard=True), _three_files())
    assert result.status == "succeeded", result.reason
    assert not [r for r in list_audit(job_id) if r.action == "step_back"]


def _fix_one_at_a_time() -> Script:
    script: Script = [tool_reply("run_tests", "t0")]  # step 1: 3 failed
    for i in range(3):  # steps 2-7: fix one file, run the tests (2, 1, 0 failed)
        script.append(tool_reply("write_file", f"w{i}", path=f"src/n{i}.ts", content=FIXED))
        script.append(tool_reply("run_tests", f"t{i + 1}"))
    return [*script, tool_reply("finish", "f", status="succeeded", summary="fixed")]  # step 8


def test_the_step_budget_grows_while_tests_improve(
    use_script: Callable[[Script], FakeLLM], small_budget: None
) -> None:
    use_script(_fix_one_at_a_time())
    job_id, result = _start(_task(), _three_files())
    # the base cap of 4 would have stopped it before the second fix; each better run_tests
    # added 3 steps (4 -> 7 -> 9, the ceiling)
    assert result.status == "succeeded"
    assert [r.action for r in list_audit(job_id)][-1] == "finish"


def test_a_stalled_job_still_stops_at_the_base_cap(
    use_script: Callable[[Script], FakeLLM], small_budget: None
) -> None:
    use_script([tool_reply("run_tests", f"t{i}") for i in range(8)])
    _, result = _start(_task(), _three_files())
    assert result.status == "failed"
    assert result.reason == "step cap of 4 reached"


def test_a_task_with_its_own_step_cap_keeps_it_fixed(
    use_script: Callable[[Script], FakeLLM], small_budget: None
) -> None:
    use_script(_fix_one_at_a_time())
    _, result = _start(_task(max_steps=4), _three_files())
    assert result.status == "failed"
    assert result.reason == "step cap of 4 reached"


def test_the_stall_nudge_repeats_and_a_revisit_is_named(
    use_script: Callable[[Script], FakeLLM],
) -> None:
    old, new = "_.pluck(xs, 'name')", "_.map(xs, 'name')"
    script: Script = [
        tool_reply("replace_in_file", "r1", path="src/names.ts", old_text=old, new_text=new),
        tool_reply("replace_in_file", "r2", path="src/names.ts", old_text=new, new_text=old),
    ]
    script += [tool_reply("search_code", f"s{i}", query=f"q{i}") for i in range(10)]
    fake = use_script([*script, tool_reply("finish", "f", status="failed", summary="stuck")])
    _start(_task(progress_guard=True), _repo())

    step2 = _tool_messages(fake.requests[2])[-1]
    assert "puts back text in src/names.ts that your edit at step 1 replaced" in step2
    last = fake.requests[-1]
    nudges = sum("without changing any file" in str(m.content) for m in last.messages)
    assert nudges == 2  # after 5 and after 10 idle turns
