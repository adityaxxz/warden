"""The job every chaos run executes: fix a lodash 4 break, push, open a PR, comment, finish.

The scripted LLM is stateless: the reply depends only on how many assistant turns the request
already contains. After a crash, DBOS replays recorded LLM results, and any call it has to make
again gets exactly the same reply, so the script stays in step across restarts.
"""

import os
import time
from typing import Any

from warden.agent.loop import AgentTask
from warden.llm.types import LLMRequest, LLMResponse, ToolCall, Usage
from warden.tools.fake import FakeRepo

BRANCH = "warden/lodash-pluck"
BROKEN = "import _ from 'lodash';\nexport const names = (xs) => _.pluck(xs, 'name');\n"
FIXED = "import _ from 'lodash';\nexport const names = (xs) => _.map(xs, 'name');\n"

POLICY = """
deny:
  - id: no-push-main
    tools: git_push
    branches: main
allow:
  - id: warden-branches
    tools: [git_push, open_pr, post_comment]
    branches: "warden/*"
  - id: comments
    tools: post_comment
"""

# 3.6: the same job, but a person must approve the pull request (the D-25 durable wait).
ASK_POLICY = (
    POLICY
    + """ask:
  - id: approve-pr
    tools: open_pr
    reason: A person approves every pull request.
"""
)

TURNS: list[tuple[str, dict[str, Any]]] = [
    ("read_file", {"path": "src/names.ts"}),
    ("write_file", {"path": "src/names.ts", "content": FIXED}),
    ("run_tests", {}),
    ("git_push", {"branch": BRANCH}),
    ("open_pr", {"branch": BRANCH, "title": "Replace _.pluck", "body": "lodash 4 removed it."}),
    ("post_comment", {"pr_number": 1, "body": "Tests pass on the new branch."}),
    ("finish", {"status": "succeeded", "summary": "Fixed, pushed, PR #1 opened and commented."}),
]
SIDE_EFFECT_TOOLS = ("git_push", "open_pr", "post_comment")
TOOL_CALLS = len(TURNS)

TASK = AgentTask(
    goal="lodash 4 removed _.pluck: fix src/names.ts, push a warden/ branch, open a PR, comment.",
    llm_policy="pinned_model",
    pinned="fake",
    context_mode="none",
)


def respond(request: LLMRequest, _index: int) -> LLMResponse:
    # The VM variant slows turns down so a reboot lands mid-run (runbook); 0 locally and in CI.
    delay = float(os.environ.get("CHAOS_TURN_DELAY_S", "0"))
    if delay:
        time.sleep(delay)
    turn = sum(1 for m in request.messages if m.role == "assistant")
    name, args = TURNS[min(turn, TOOL_CALLS - 1)]
    return LLMResponse(
        provider="fake",
        model="chaos-script",
        tool_calls=[ToolCall(id=f"t{turn}", name=name, arguments=args)],
        usage=Usage(input_tokens=10, output_tokens=5, total_tokens=15),
    )


def new_repo(policy: str = POLICY) -> FakeRepo:
    return FakeRepo(
        {"src/names.ts": BROKEN, ".warden/policy.yaml": policy},
        test_expectations={"src/names.ts": "_.map("},
    )
