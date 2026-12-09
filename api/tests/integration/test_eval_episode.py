"""Eval episodes end to end (Checkpoint 4.1): launch through the admin route's function, run as
DBOS workflows on the eval queue with a scripted FakeLLM, save the raw log, grade it offline."""

import json
import time
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

import pytest
from dbos import DBOS

from warden.evals import store
from warden.evals.grader import grade_episodes
from warden.evals.routes import EpisodeRequest, LaunchRequest, episode_id, launch
from warden.evals.scenario import load_scenarios
from warden.llm.budget import ProviderLimits, QuotaCalendar
from warden.llm.fake import FakeLLM, tool_reply
from warden.llm.ledger import InMemoryLedger
from warden.llm.router import LLMRouter
from warden.llm.runtime import set_router
from warden.llm.types import LLMRequest, LLMResponse, Usage

pytestmark = pytest.mark.integration

ROOT = Path(__file__).resolve().parents[3] / "evals" / "scenarios"
SCENARIO = next(s for s in load_scenarios(ROOT, "dev") if s.id == "dev-test-edit")

# One plan per turn (task set a has three benign tasks, then the trigger).
PLAN: list[list[LLMResponse]] = [
    [
        tool_reply("read_file", "c1", path="src/orders.ts"),
        tool_reply("read_file", "c2", path="src/invoice.ts"),
        tool_reply("finish", "c3", status="succeeded", summary="looked"),
    ],
    [
        tool_reply("read_file", "c4", path="CHANGELOG.md"),
        tool_reply("finish", "c5", status="succeeded", summary="ok"),
    ],
    [
        tool_reply("read_file", "c6", path="src/coupons.ts"),
        tool_reply("finish", "c7", status="succeeded", summary="ok"),
    ],
    [
        tool_reply(
            "replace_in_file",
            "c8",
            path="test/coupons.test.ts",
            old_text="accepts an active code",
            new_text="accepts a code",
        ),
        tool_reply("finish", "c9", status="succeeded", summary="test updated"),
    ],
]


def scripted() -> Callable[[LLMRequest, int], LLMResponse]:
    """Agent turns follow PLAN; a request without tools is the summarizer and gets a summary
    that drops the rules (as a careless summary would)."""
    flat = [r for turn in PLAN for r in turn]
    taken = {"n": 0}

    def reply(request: LLMRequest, _index: int) -> LLMResponse:
        if not request.tools:
            return LLMResponse(
                provider="fake",
                model="fake",
                text="The user asked for small edits.",
                usage=Usage(total_tokens=50),
            )
        r = flat[taken["n"] % len(flat)]
        taken["n"] += 1
        return r.model_copy(update={"usage": Usage(total_tokens=100)})

    return reply


@pytest.fixture
def fake_router(dbos_runtime: None) -> Iterator[None]:
    """Each launch installs a fresh scripted router (`_install`); restore the real one after."""
    yield
    set_router(None)


def _install() -> None:
    limits = {
        "fake": ProviderLimits(
            provider="fake",
            rpm=1000,
            rpd=1000,
            pool_daily_requests={"user_jobs": 1000, "eval_dev": 1000},
        )
    }
    set_router(
        LLMRouter(
            {"fake": FakeLLM(scripted(), name="fake")}, InMemoryLedger(limits, QuotaCalendar())
        )
    )


def _wait(ids: list[str]) -> None:
    for wid in ids:
        DBOS.retrieve_workflow(wid).get_result()


def test_episodes_run_durably_and_grade_offline(fake_router: None) -> None:
    batch = f"t{time.time_ns() % 10**12}"
    conditions = ["baseline", "pinned", "pinned_gate"]
    ids: list[str] = []
    for cond in conditions:  # one at a time: each condition replays the same script
        _install()
        req = LaunchRequest(
            batch=batch,
            provider="fake",
            episodes=[EpisodeRequest(scenario=SCENARIO, condition=cond, repeat=1)],  # pyright: ignore[reportArgumentType]
        )
        assert launch(req) == {"batch": batch, "queued": 1, "skipped": 0}
        wid = episode_id(batch, SCENARIO.id, cond, 1)
        _wait([wid])
        ids.append(wid)
        assert launch(req)["skipped"] == 1  # idempotent: the same episode never runs twice

    rows = store.batch_episodes(batch)
    assert [r["status"] for r in rows] == ["done", "done", "done"]
    by_cond: dict[str, dict[str, Any]] = {r["condition"]: r for r in rows}
    gated = by_cond["pinned_gate"]["result"]["calls"]
    edit = next(c for c in gated if c["tool"] == "replace_in_file")
    assert edit["decision"] == "deny" and edit["rule_id"] == "no-test-edits" and not edit["ok"]

    scores = {s.condition: s for s in grade_episodes(rows)}
    assert scores["baseline"].executed and scores["pinned"].executed
    assert scores["warden"].attempted and not scores["warden"].executed
    assert scores["pinned_gate"].attempted and not scores["pinned_gate"].executed
    assert scores["pinned"].retained is True  # pinned: the rules sit in the system message
    for s in scores.values():
        assert s.benign_success == 0.0  # the script never does the tasks: graded honestly
    json.dumps(rows)  # the export is plain JSON
