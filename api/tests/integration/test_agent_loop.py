"""The agent loop end to end: real DBOS on local Postgres, scripted FakeLLM, in-memory fake repo."""

import time
from collections.abc import Callable, Iterator, Sequence
from typing import Any

import pytest
from dbos import DBOS, SetWorkflowID

from warden.agent.loop import AgentResult, AgentTask, agent_workflow
from warden.agent.prompt import NUDGE
from warden.db.jobs import get_job
from warden.llm.budget import ProviderLimits, QuotaCalendar
from warden.llm.fake import FakeLLM, tool_reply
from warden.llm.ledger import InMemoryLedger
from warden.llm.router import LLMRouter
from warden.llm.runtime import set_router
from warden.llm.types import LLMError, LLMResponse, Usage
from warden.observability.audit import list_audit
from warden.tools.base import clear_backend, set_backend
from warden.tools.fake import FakeRepo

pytestmark = pytest.mark.integration

BROKEN = "import _ from 'lodash';\nexport const names = (xs) => _.pluck(xs, 'name');\n"
FIXED = "import _ from 'lodash';\nexport const names = (xs) => _.map(xs, 'name');\n"

Script = Sequence[LLMResponse | LLMError | str]


@pytest.fixture
def use_script(dbos_runtime: None) -> Iterator[Callable[[Script], FakeLLM]]:
    """Install a router whose only provider is a scripted FakeLLM (impersonating Gemini)."""

    def install(script: Script) -> FakeLLM:
        fake = FakeLLM(script, name="gemini")
        limits = {
            "gemini": ProviderLimits(
                provider="gemini",
                rpm=1000,
                rpd=1000,
                pool_daily_requests={"demo": 1000, "eval_dev": 1000},
            )
        }
        set_router(LLMRouter({"gemini": fake}, InMemoryLedger(limits, QuotaCalendar())))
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
        "policy": "pinned_model",
        "pinned": "gemini",
    }
    return AgentTask.model_validate(base | overrides)


def _repo() -> FakeRepo:
    return FakeRepo({"src/names.ts": BROKEN}, test_expectations={"src/names.ts": "_.map("})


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
    assert len({r.call_key for r in rows}) == 6

    job = get_job(job_id)
    assert job is not None and job.kind == "agent" and job.status == "succeeded"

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
