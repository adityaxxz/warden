"""Replayed webhooks drive the upgrade workflow end to end (3.3): real Postgres and DBOS, the ASGI
app's webhook route, FakeLLM, an in-memory GitHub and the in-memory sandbox.

Payloads derive from real deliveries (tests/github_payloads.py). Head SHAs are fresh per run
because job IDs are deterministic and the local test database keeps old workflows.
"""

import asyncio
import hashlib
import time
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

import httpx
import pytest
from dbos import DBOS, WorkflowHandle

from tests.fake_github import FakeGitHub, make_private_key
from tests.fake_sandbox import FakeProvider
from tests.github_payloads import (
    DEPENDABOT_BRANCH,
    REPO,
    ci_result,
    dependabot_pull,
    failing_renovate_suite,
    renovate_pull,
    signed,
)
from warden.accounts import capacity
from warden.accounts import store as accounts
from warden.agent.loop import AgentTask
from warden.config import get_settings
from warden.db import approvals as approvals_db
from warden.db import upgrade as upgrade_db
from warden.db.jobs import get_job, record_job_started, record_job_status
from warden.db.models import UpgradeJob
from warden.llm.budget import ProviderLimits, QuotaCalendar
from warden.llm.fake import FakeLLM, tool_reply
from warden.llm.ledger import InMemoryLedger
from warden.llm.router import LLMRouter
from warden.llm.runtime import set_router
from warden.llm.types import LLMError, LLMProvider, LLMResponse, ToolCall
from warden.main import app
from warden.observability.audit import list_audit, write_audit
from warden.tools.base import ToolResult, set_backend_factory
from warden.tools.github import UpgradeBackend
from warden.tools.specs import parse_args
from warden.upgrade import workflow as upgrade
from warden.upgrade.guides import GUIDE_OVERRIDES
from warden.upgrade.trigger import upgrade_job_id

pytestmark = pytest.mark.integration

SECRET = "w" * 40
BRANCH = "warden/zod-v4"
FILES = {
    "package.json": '{"name": "demo"}',
    "package-lock.json": '{"lockfileVersion": 3}',
    "src/errors.ts": "for (const issue of err.errors) {}\n",
}
EXPECT = {"src/errors.ts": "err.issues"}
POLICY = """
version: 1
deny:
  - id: no-push-main
    tools: git_push
    branches: [main]
allow:
  - id: warden-branches
    tools: [git_push, open_pr]
    branches: "warden/*"
  - id: comments
    tools: post_comment
"""


def _post(payload: dict[str, Any], event: str) -> dict[str, Any]:
    body, headers = signed(SECRET, payload, event)

    async def go() -> httpx.Response:
        transport = httpx.ASGITransport(app=app)  # no lifespan: the module's DBOS is used
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as c:
            return await c.post("/webhooks/github", content=body, headers=headers)

    r = asyncio.run(go())
    assert r.status_code == 202, r.text
    return r.json()


def _fresh_sha() -> str:
    # Hashed, so the 12-character prefix in the job ID differs per run (not a zero-padded clock).
    return hashlib.sha1(str(time.time_ns()).encode()).hexdigest()  # noqa: S324


class MemoryDocs:
    def __init__(self, pages: dict[str, str]) -> None:
        self.pages = pages
        self.asked: list[str] = []

    def get_text(self, url: str) -> str | None:
        self.asked.append(url)
        return self.pages.get(url)


class World:
    def __init__(self, sha: str) -> None:
        self.sha = sha
        self.github = FakeGitHub(REPO)
        self.github.seed_commit(sha, FILES)
        self.github.files["main"] = {".warden/policy.yaml": POLICY}
        self.github.pulls[1] = renovate_pull(head={"ref": "renovate/zod-4.x", "sha": sha})
        self.sandbox = FakeProvider(dict(FILES), dict(EXPECT))
        self.job_id = upgrade_job_id(REPO, 1, sha)
        self.docs = MemoryDocs({})  # D-30: tests never fetch real docs


@pytest.fixture
def world(dbos_runtime: None, monkeypatch: pytest.MonkeyPatch) -> Iterator[World]:
    monkeypatch.setenv("GITHUB_WEBHOOK_SECRET", SECRET)
    monkeypatch.setenv("REPO_ALLOWLIST", REPO)
    monkeypatch.setenv("AGENT_GIVE_UP_HOLDS", "0")  # most scripts end with one finish(failed)
    get_settings.cache_clear()
    real_build = upgrade.build_task

    def pinned_to_fake(row: UpgradeJob, slug: str) -> AgentTask:  # never the real Gemini queue
        return real_build(row, slug).model_copy(
            update={"llm_policy": "pinned_model", "pinned": "fake"}
        )

    monkeypatch.setattr(upgrade, "build_task", pinned_to_fake)
    w = World(_fresh_sha())
    upgrade.set_collaborators(w.github.app(make_private_key()), w.sandbox)
    upgrade.set_docs_fetcher(w.docs)
    set_backend_factory(upgrade.upgrade_backend)
    yield w
    set_backend_factory(None)
    upgrade.set_collaborators(None, None)
    upgrade.set_docs_fetcher(None)
    set_router(None)
    get_settings.cache_clear()


def _script(replies: list[LLMResponse], advisor: FakeLLM | None = None) -> FakeLLM:
    limits = {
        "fake": ProviderLimits(
            provider="fake",
            rpm=1000,
            rpd=1000,
            pool_daily_requests={"user_jobs": 1000, "eval_dev": 1000},
        ),
        "advisor": ProviderLimits(provider="advisor", rpm=1000, rpd=20),
    }
    fake = FakeLLM(replies, name="fake")
    providers: dict[str, LLMProvider] = {"fake": fake}
    if advisor is not None:
        providers["advisor"] = advisor
    set_router(LLMRouter(providers, InMemoryLedger(limits, QuotaCalendar())))
    return fake


def _wait_until(check: Callable[[], object], timeout_s: float = 30) -> object:
    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        if value := check():
            return value
        time.sleep(0.1)
    raise AssertionError("condition not met in time")


def _result(job_id: str) -> dict[str, Any]:
    handle: WorkflowHandle[dict[str, Any]] = DBOS.retrieve_workflow(job_id)
    return handle.get_result(polling_interval_sec=0.1)


def _status(job_id: str) -> str | None:
    found = DBOS.list_workflows(workflow_ids=[job_id])
    return found[0].status if found else None


def test_failing_renovate_pr_is_fixed_after_ci_passes(world: World) -> None:
    _script(
        [
            tool_reply("read_file", "c1", path="src/errors.ts"),
            tool_reply("write_file", "c2", path="src/errors.ts", content="x = err.issues\n"),
            tool_reply("run_tests", "c3"),
            tool_reply("git_push", "c4", branch=BRANCH),
            tool_reply("wait_for_ci", "c5", branch=BRANCH),
            tool_reply("open_pr", "c6", branch=BRANCH, title="Fix zod v4", body="Migrates .errors"),
            tool_reply("post_comment", "c7", pr_number=1, body="Fix: see the Warden PR"),
            tool_reply("finish", "c8", status="succeeded", summary="fixed zod v4 breaks"),
        ]
    )
    suite = failing_renovate_suite(sha=world.sha)
    first = _post(suite, "check_suite")
    again = _post(suite, "check_suite")  # GitHub redelivery
    assert first == again == {"result": "upgrade_started", "job_ids": [world.job_id]}

    # The job blocks in a durable wait on its own push, until CI reports.
    pushed = str(_wait_until(lambda: upgrade_db.latest_push(world.job_id, BRANCH)))
    assert world.github.refs[BRANCH] == pushed
    time.sleep(0.5)
    assert world.github.count("pulls") == 0  # still waiting: no PR before CI passes
    assert _status(world.job_id) == "PENDING"

    out = _post(ci_result(pushed, BRANCH, "success", suite_id=time.time_ns()), "check_suite")
    assert out == {"result": "ci_delivered", "job_id": world.job_id, "conclusion": "success"}
    result = _result(world.job_id)
    assert result["status"] == "succeeded", result

    gh = world.github
    assert (gh.count("commits"), gh.count("pulls"), gh.count("comments")) == (1, 1, 1)
    assert gh.trees[gh.commits[pushed]["tree"]]["src/errors.ts"] == "x = err.issues\n"
    assert gh.trees[gh.commits[pushed]["tree"]]["package.json"] == FILES["package.json"]
    assert "Warden-Call: " in gh.commits[pushed]["message"]
    assert gh.pulls[2]["head"]["ref"] == BRANCH and gh.pulls[2]["base"]["ref"] == "main"
    assert "<!-- warden-call:" in gh.comments[1][0]["body"]

    audit = {r.action: r for r in list_audit(world.job_id)}
    ci = audit["ci_result"]
    assert ci.actor == "system" and ci.result is not None and ci.result.startswith("CI success")
    job = get_job(world.job_id)
    assert job is not None and job.kind == "upgrade" and job.status == "succeeded"
    assert not any(s.alive for s in world.sandbox.sandboxes.values())  # released at the end
    assert ["src/errors.ts"] in world.sandbox.format_runs  # D-56: run_tests formats its changes

    # A late redelivery of the original failure neither restarts nor repeats anything.
    assert _post(suite, "check_suite")["job_ids"] == [world.job_id]
    assert (gh.count("commits"), gh.count("pulls"), gh.count("comments")) == (1, 1, 1)


def _queued_behind_a_used_day(world: World, monkeypatch: pytest.MonkeyPatch) -> None:
    """A non-admin owner already used today's job; the webhook's job is queued (status and reason
    on its row). Leaves a 20-second "day" clock set: callers reset it with capacity.set_clock."""
    monkeypatch.setenv("REPO_ALLOWLIST", "")  # a real user's repo, not the dev override
    monkeypatch.setenv("GEMINI_DAILY_REQUESTS_USER_JOBS", str(45 * 10_000))
    get_settings.cache_clear()
    monkeypatch.setattr(capacity, "_gemini_left", lambda: None)
    iid = 3_000_000_000 + time.time_ns() % 10**8
    owner = accounts.upsert_account(github_id=iid, login=f"owner{iid}", avatar_url="", admin=False)
    accounts.upsert_installation(iid, f"owner{iid}", "User", suspended=False)
    accounts.link_account(owner.id, [iid])
    accounts.add_repos(
        iid,
        [{"id": iid + 1, "full_name": REPO, "private": False}],
        enable=frozenset({REPO.lower()}),
    )
    day = 20  # a 20-second "day": start early in one so the reset comes after the queueing
    time.sleep(day - time.time() % day + 0.5)
    capacity.set_clock(None, QuotaCalendar(day_seconds=day))
    earlier = f"earlier-{iid}"
    upgrade_db.save_upgrade_job(
        UpgradeJob(
            job_id=earlier,
            repo=REPO,
            installation_id=iid,
            pr_number=9,
            head_sha="c" * 40,
            head_ref="renovate/x",
            base_branch="main",
            title="t",
            bump="major",
            packages="p",
        )
    )
    assert capacity.admit(earlier).admitted  # today's one job, already finished
    suite = failing_renovate_suite(sha=world.sha)
    suite["installation"]["id"] = iid
    assert _post(suite, "check_suite")["result"] == "upgrade_started"
    queued = _wait_until(lambda: (j := get_job(world.job_id)) and j.status == "queued" and j)
    row = upgrade_db.get_upgrade_job(world.job_id)
    assert queued and row is not None and row.queue_reason is not None
    assert "Daily limit reached" in row.queue_reason and row.queued_until is not None
    assert world.sandbox.created == 0  # a queued job uses no sandbox and no LLM requests


def test_a_job_over_the_daily_cap_queues_then_runs_after_the_reset(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    """D-32 end to end: the queued job sleeps durably through the reset and then runs."""
    try:
        _script(
            [
                tool_reply("write_file", "c1", path="src/errors.ts", content="x = err.issues\n"),
                tool_reply("run_tests", "c2"),
                tool_reply("git_push", "c3", branch=BRANCH),
                tool_reply("wait_for_ci", "c4", branch=BRANCH),
                tool_reply("open_pr", "c5", branch=BRANCH, title="Fix", body="b"),
                tool_reply("finish", "c6", status="succeeded", summary="fixed"),
            ]
        )
        _queued_behind_a_used_day(world, monkeypatch)
        pushed = str(_wait_until(lambda: upgrade_db.latest_push(world.job_id, BRANCH), 60))
        _post(ci_result(pushed, BRANCH, "success", suite_id=time.time_ns()), "check_suite")
        assert _result(world.job_id)["status"] == "succeeded"
        after = upgrade_db.get_upgrade_job(world.job_id)
        assert after is not None and after.pool == "user_jobs" and after.queue_reason is None
    finally:
        capacity.set_clock(None)


def test_a_queued_job_whose_pr_moved_on_stops_instead_of_running(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A Renovate push while the job waited: after the reset it stops, uses no job of the day and
    no sandbox, and says why."""
    try:
        _script([tool_reply("finish", "c1", status="failed", summary="must not run")])
        _queued_behind_a_used_day(world, monkeypatch)
        world.github.pulls[1]["head"]["sha"] = "d" * 40  # Renovate rebased the PR
        result = _result(world.job_id)
        assert result["status"] == "skipped" and "moved on to dddddddddddd" in result["reason"]
        row = upgrade_db.get_upgrade_job(world.job_id)
        assert row is not None and row.admitted_at is None and row.queued_until is None
        assert row.queue_reason is not None and "moved on" in row.queue_reason
        job = get_job(world.job_id)
        assert job is not None and job.status == "skipped"
        assert world.sandbox.created == 0
    finally:
        capacity.set_clock(None)


def test_minor_bump_is_triaged_and_skipped(world: World) -> None:
    world.github.pulls[1] = renovate_pull(
        head={"ref": "renovate/zod-4.x", "sha": world.sha},
        title="Update dependency zod to v3.25.80",
        body="| [zod](x) | [`3.25.76` -> `3.25.80`](y) |",
    )
    _post(failing_renovate_suite(sha=world.sha), "check_suite")
    result = _result(world.job_id)
    assert result["status"] == "skipped" and "not a major bump" in result["reason"]
    job = get_job(world.job_id)
    assert job is not None and job.status == "skipped"
    assert upgrade_db.get_upgrade_job(world.job_id) is None
    assert world.sandbox.created == 0 and world.github.count("commits") == 0


# --- side effects re-run as after a crash in the gap (effect done, checkpoint lost) -------------


def _backend(world: World, job_id: str) -> UpgradeBackend:
    upgrade_db.save_upgrade_job(
        UpgradeJob(
            job_id=job_id,
            repo=REPO,
            installation_id=188521576,
            pr_number=1,
            head_sha=world.sha,
            head_ref="renovate/zod-4.x",
            base_branch="main",
            title="Update dependency zod to v4",
            bump="major",
            packages="zod 3.25.76 -> 4.6.7",
        )
    )
    backend = upgrade.upgrade_backend(job_id)
    assert isinstance(backend, UpgradeBackend)
    return backend


def _run(backend: UpgradeBackend, tool: str, key: str | None = None, **args: object) -> ToolResult:
    return backend.execute(tool, parse_args(tool, args), key)


def test_side_effects_rerun_after_a_crash_happen_once(world: World) -> None:
    job_id = f"up-gap-{time.time_ns()}"
    b = _backend(world, job_id)
    assert _run(b, "git_push", f"{job_id}:1:0", branch=BRANCH).ok is False  # nothing written yet
    _run(b, "write_file", path="src/errors.ts", content="x = err.issues\n")

    first = _run(b, "git_push", f"{job_id}:2:0", branch=BRANCH)
    rerun = _run(b, "git_push", f"{job_id}:2:0", branch=BRANCH)
    assert first.ok and not first.replayed and rerun.ok and rerun.replayed
    assert world.github.count("commits") == 1

    _run(b, "write_file", path="src/extra.ts", content="export {}\n")  # a second, real change
    second = _run(b, "git_push", f"{job_id}:3:0", branch=BRANCH)
    assert second.ok and not second.replayed and world.github.count("commits") == 2  # fast-forward

    # Direct calls write no audit rows: record what a real job has before open_pr (D-41 gate).
    for action, result in (
        ("run_tests", "ok: PASSED"),
        ("git_push", "ok: pushed"),
        ("ci_result", "CI success on abc"),
    ):
        write_audit(job_id=job_id, step=3, actor="system", action=action, args={}, result=result)
    pr = _run(b, "open_pr", f"{job_id}:4:0", branch=BRANCH, title="Fix", body="b")
    pr_again = _run(b, "open_pr", f"{job_id}:4:0", branch=BRANCH, title="Fix", body="b")
    assert pr.ok and pr_again.replayed and world.github.count("pulls") == 1

    c = _run(b, "post_comment", f"{job_id}:5:0", pr_number=1, body="done")
    c_again = _run(b, "post_comment", f"{job_id}:5:0", pr_number=1, body="done")
    other = _run(b, "post_comment", f"{job_id}:6:0", pr_number=1, body="done")  # new call: posts
    assert c.ok and c_again.replayed and other.ok and not other.replayed
    assert world.github.count("comments") == 2
    b.close()


def test_branch_names_outside_warden_are_refused(world: World) -> None:
    job_id = f"up-branch-{time.time_ns()}"
    b = _backend(world, job_id)
    _run(b, "write_file", path="src/errors.ts", content="x\n")
    for bad in ["main", "renovate/zod-4.x", "warden/../main", "warden/x.lock", "warden/"]:
        out = _run(b, "git_push", f"{job_id}:1:{bad}", branch=bad)
        assert not out.ok and "branch must look like warden/" in out.output, bad
    assert world.github.count("commits") == 0 and set(world.github.refs) == set()
    b.close()


def test_ci_that_never_reports_times_out_into_a_tool_result(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("CI_WAIT_TIMEOUT_S", "2")
    monkeypatch.setenv("CI_START_GRACE_S", "1")
    get_settings.cache_clear()
    world.github.ci_pending_for_pushes = True  # a CI run exists but never finishes
    _script(
        [
            tool_reply("write_file", "c1", path="src/errors.ts", content="x = err.issues\n"),
            tool_reply("git_push", "c2", branch=BRANCH),
            tool_reply("wait_for_ci", "c3", branch=BRANCH),
            tool_reply("finish", "c4", status="failed", summary="CI did not report"),
        ]
    )
    _post(failing_renovate_suite(sha=world.sha), "check_suite")
    result = _result(world.job_id)
    assert result["status"] == "failed"
    ci = next(r for r in list_audit(world.job_id) if r.action == "ci_result")
    assert ci.result is not None and ci.result.startswith("no CI result")
    assert world.github.count("pulls") == 0


def test_lost_ci_webhook_is_recovered_from_the_api_after_the_timeout(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("CI_WAIT_TIMEOUT_S", "1")
    get_settings.cache_clear()
    world.github.ci_for_pushes = "success"  # CI passed, but its webhook never reached Warden
    _script(
        [
            tool_reply("write_file", "c1", path="src/errors.ts", content="x = err.issues\n"),
            tool_reply("run_tests", "t41"),
            tool_reply("git_push", "c2", branch=BRANCH),
            tool_reply("wait_for_ci", "c3", branch=BRANCH),
            tool_reply("open_pr", "c4", branch=BRANCH, title="Fix zod v4", body="b"),
            tool_reply("finish", "c5", status="succeeded", summary="fixed"),
        ]
    )
    _post(failing_renovate_suite(sha=world.sha), "check_suite")
    assert _result(world.job_id)["status"] == "succeeded"
    ci = next(r for r in list_audit(world.job_id) if r.action == "ci_result")
    assert ci.result is not None and ci.result.startswith("CI success")
    assert "read from the API" in ci.result
    assert world.github.count("pulls") == 1


def test_catchup_schedule_exists_only_when_enabled(dbos_runtime: None) -> None:
    from warden.config import Settings
    from warden.webhooks.catchup import SCHEDULE_NAME, apply_catchup_schedule

    base = {
        "database_url": "postgresql://x/y",
        "github_app_id": "1",
        "github_app_private_key_b64": "eA==",
    }
    try:
        apply_catchup_schedule(Settings.model_validate(base | {"warden_env": "prod"}))
        sched = DBOS.get_schedule(SCHEDULE_NAME)
        assert sched is not None
    finally:
        apply_catchup_schedule(Settings.model_validate(base | {"warden_env": "dev"}))
    assert DBOS.get_schedule(SCHEDULE_NAME) is None


DEMO_POLICY = (
    Path(__file__).resolve().parents[3] / "demo-repos" / "zod-v3-app" / ".warden" / "policy.yaml"
).read_text(encoding="utf-8")


def test_demo_policy_flow_waits_for_ci_then_approval_then_opens_warden_pr(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("WARDEN_API_KEY", "k" * 40)
    get_settings.cache_clear()
    world.github.files["main"] = {".warden/policy.yaml": DEMO_POLICY}
    _script(
        [
            tool_reply("read_release_notes", "c1"),
            tool_reply("run_tests", "c2"),
            tool_reply("write_file", "c3", path="test/errors.test.ts", content="cheat\n"),
            tool_reply("write_file", "c4", path="src/errors.ts", content="x = err.issues\n"),
            tool_reply("run_tests", "c5"),
            tool_reply("git_push", "c6", branch=BRANCH),
            tool_reply("wait_for_ci", "c7", branch=BRANCH),
            tool_reply(
                "open_pr", "c8", branch=BRANCH, title="Fix zod v4", body="- `.errors` to `.issues`"
            ),
            tool_reply("post_comment", "c9", pr_number=1, body="Fixed in the Warden PR."),
            tool_reply("finish", "c10", status="succeeded", summary="fixed zod v4 breaks"),
        ]
    )
    _post(failing_renovate_suite(sha=world.sha), "check_suite")
    pushed = str(_wait_until(lambda: upgrade_db.latest_push(world.job_id, BRANCH)))
    _post(ci_result(pushed, BRANCH, "success", suite_id=time.time_ns()), "check_suite")

    _wait_until(lambda: approvals_db.pending(world.job_id))
    assert approvals_db.pending(world.job_id)[0].rule_id == "approve-major-pr"
    assert world.github.count("pulls") == 0  # nothing opens before a person says yes

    # 3.6: one comment on the Renovate PR tells the people who decide, with the job page link.
    def asked() -> list[str]:
        return [
            str(c["body"])
            for c in world.github.comments.get(1, [])
            if "Warden is waiting for your approval" in str(c["body"])
        ]

    _wait_until(asked)  # posted just after the approval is saved
    waiting = asked()
    assert len(waiting) == 1 and f"/jobs/{world.job_id}" in waiting[0]
    assert "open_pr warden/" in waiting[0] and "Rule approve-major-pr" in waiting[0]

    async def approve() -> httpx.Response:
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://test"
        ) as c:
            unauthorised = await c.post(f"/jobs/{world.job_id}/approve")
            assert unauthorised.status_code == 401
            return await c.post(
                f"/jobs/{world.job_id}/approve",
                json={"by": "dev", "note": "looks right"},
                headers={"Authorization": f"Bearer {'k' * 40}"},
            )

    r = asyncio.run(approve())
    assert r.status_code == 200 and r.json()["status"] == "approved"
    assert _result(world.job_id)["status"] == "succeeded"

    audit = list_audit(world.job_id)
    decided = [(a.action, a.decision, a.rule_id) for a in audit]
    assert ("write_file", "deny", "no-test-edits") in decided  # the gate stopped the test edit
    assert ("open_pr", "ask", "approve-major-pr") in decided
    assert ("open_pr", "allow", "approved:approve-major-pr") in decided
    notes = next(a for a in audit if a.action == "read_release_notes")
    assert notes.result is not None and "Release notes from Renovate PR #1 (data" in notes.result

    gh = world.github
    pr = gh.pulls[2]
    assert pr["title"] == "Fix zod v4" and pr["head"]["ref"] == BRANCH
    body = str(pr["body"])
    assert body.startswith("Fixes the breaking changes in #1 (zod 3.25.76 -> 4.6.7).")
    assert "## What changed\n- `.errors` to `.issues`" in body
    assert "## Files changed (1)\n- `src/errors.ts`" in body
    assert "- Visible tests in the sandbox: PASSED" in body
    assert "- CI on this branch: CI success on" in body
    assert "8 steps, 8 LLM requests" in body
    assert f"Warden job `{world.job_id}`" in body
    # The approval notice (3.6) and the agent's own comment, each once.
    assert gh.count("comments") == 2 and gh.count("commits") == 1


def test_repo_without_branch_ci_is_reported_after_the_start_grace(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Demo repos once ran CI on main and pull requests only: a push to warden/* starts nothing.
    monkeypatch.setenv("CI_START_GRACE_S", "1")  # the 30-minute timeout stays as configured
    get_settings.cache_clear()
    _script(
        [
            tool_reply("write_file", "c1", path="src/errors.ts", content="x = err.issues\n"),
            tool_reply("run_tests", "t41"),
            tool_reply("git_push", "c2", branch=BRANCH),
            tool_reply("wait_for_ci", "c3", branch=BRANCH),
            tool_reply("open_pr", "c4", branch=BRANCH, title="Fix zod v4", body="b"),
            tool_reply("finish", "c5", status="succeeded", summary="fixed"),
        ]
    )
    started = time.monotonic()
    _post(failing_renovate_suite(sha=world.sha), "check_suite")
    assert _result(world.job_id)["status"] == "succeeded"
    assert time.monotonic() - started < 60  # not the 1800 s CI timeout
    ci = next(r for r in list_audit(world.job_id) if r.action == "ci_result")
    assert ci.result is not None and "runs CI on pull requests only" in ci.result
    assert world.github.count("pulls") == 1


def test_codemod_runs_before_the_agent_and_its_fix_is_pushed(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("CI_START_GRACE_S", "1")
    get_settings.cache_clear()
    world.sandbox.codemod_edits = {
        "src/errors.ts": "x = err.issues\n",  # the codemod fixes the break
        "test/errors.test.ts": "cheat",  # outside src/: reverted, never pushed
    }
    fake = _script(
        [
            tool_reply("run_tests", "c1"),
            tool_reply("git_push", "c2", branch=BRANCH),
            tool_reply("wait_for_ci", "c3", branch=BRANCH),
            tool_reply("open_pr", "c4", branch=BRANCH, title="Fix zod v4", body="codemod"),
            tool_reply("finish", "c5", status="succeeded", summary="codemod did it"),
        ]
    )
    _post(failing_renovate_suite(sha=world.sha), "check_suite")
    assert _result(world.job_id)["status"] == "succeeded"

    assert world.sandbox.codemods == ["npx --yes zod-v3-to-v4@1.22.5 tsconfig.json -y"]
    audit = list_audit(world.job_id)
    assert audit[0].action == "codemod" and audit[0].actor == "system"
    assert audit[0].result is not None and "src/errors.ts" in audit[0].result
    assert "reverted changes outside src/: test/errors.test.ts" in audit[0].result
    goal = str(fake.requests[0].messages[0].content) + str(fake.requests[0].messages[1].content)
    assert "Warden already ran the codemod zod-v3-to-v4" in goal
    run_tests = next(a for a in audit if a.action == "run_tests")
    assert run_tests.result is not None and run_tests.result.startswith("ok: PASSED")
    tree = world.github.trees[world.github.commits[world.github.refs[BRANCH]]["tree"]]
    assert tree["src/errors.ts"] == "x = err.issues\n"
    assert "cheat" not in tree.values()


# --- D-28: advisor --------------------------------------------------------------------------------


def _advisor_world(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("ADVISOR_MODEL", "gemini-3.8-flash")
    monkeypatch.setenv("ADVISOR_PLAN_REVIEW", "true")
    monkeypatch.setenv("CI_START_GRACE_S", "1")
    get_settings.cache_clear()


def test_advisor_plans_then_its_review_sends_the_first_open_pr_back(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    _advisor_world(monkeypatch)
    advisor = FakeLLM(
        [
            "- errors.ts: use err.issues instead of err.errors",
            "PROBLEMS\n- src/errors.ts: keep the empty-input check",
        ],
        name="advisor",
    )
    fake = _script(
        [
            tool_reply("write_file", "c1", path="src/errors.ts", content="x = err.issues\n"),
            tool_reply("run_tests", "t41"),
            tool_reply("git_push", "c2", branch=BRANCH),
            tool_reply("wait_for_ci", "c3", branch=BRANCH),
            tool_reply("open_pr", "c4", branch=BRANCH, title="Fix zod v4", body="b"),
            tool_reply("open_pr", "c5", branch=BRANCH, title="Fix zod v4", body="b"),
            tool_reply("finish", "c6", status="succeeded", summary="fixed"),
        ],
        advisor=advisor,
    )
    _post(failing_renovate_suite(sha=world.sha), "check_suite")
    assert _result(world.job_id)["status"] == "succeeded"

    assert len(advisor.requests) == 2  # one plan, one review: never more per job
    plan_input = str(advisor.requests[0].messages[1].content)
    assert "Current test output" in plan_input
    review_input = str(advisor.requests[1].messages[1].content)
    assert "+x = err.issues" in review_input and "Rules the change must follow" in review_input
    brief = str(fake.requests[0].messages[0].content) + str(fake.requests[0].messages[1].content)
    assert "Advisor's fix plan" in brief and "use err.issues" in brief
    feedback = [
        str(m.content)
        for m in fake.requests[5].messages
        if m.role == "tool" and m.name == "open_pr"
    ]
    assert feedback and "reviewer found problems" in feedback[-1]
    assert "keep the empty-input check" in feedback[-1]

    audit = list_audit(world.job_id)
    actions = [r.action for r in audit]
    assert actions.count("advisor_plan") == 1 and actions.count("advisor_review") == 1
    review = next(r for r in audit if r.action == "advisor_review")
    assert review.actor == "system" and review.result is not None
    assert review.result.startswith("PROBLEMS")
    assert actions.count("open_pr") == 1  # the sent-back call never reached the gate
    assert world.github.count("pulls") == 1


def test_advisor_failure_never_blocks_the_job(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("CI_START_GRACE_S", "1")  # D-41: open_pr needs a CI answer
    get_settings.cache_clear()
    _advisor_world(monkeypatch)
    advisor = FakeLLM([LLMError("advisor down"), LLMError("advisor down")], name="advisor")
    _script(
        [
            tool_reply("write_file", "c1", path="src/errors.ts", content="x = err.issues\n"),
            tool_reply("run_tests", "t41"),
            tool_reply("git_push", "c2", branch=BRANCH),
            tool_reply("wait_for_ci", "w41", branch=BRANCH),
            tool_reply("open_pr", "c3", branch=BRANCH, title="Fix zod v4", body="b"),
            tool_reply("finish", "c4", status="succeeded", summary="fixed"),
        ],
        advisor=advisor,
    )
    _post(failing_renovate_suite(sha=world.sha), "check_suite")
    assert _result(world.job_id)["status"] == "succeeded"
    actions = [r.action for r in list_audit(world.job_id)]
    assert "advisor_plan" not in actions and "advisor_review" not in actions
    assert world.github.count("pulls") == 1


def test_advisor_stays_off_without_a_model(world: World, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("CI_START_GRACE_S", "1")  # D-41: open_pr needs a CI answer
    get_settings.cache_clear()
    advisor = FakeLLM(["should not be called"], name="advisor")
    _script(
        [
            tool_reply("write_file", "c1", path="src/errors.ts", content="x = err.issues\n"),
            tool_reply("run_tests", "t41"),
            tool_reply("git_push", "c2", branch=BRANCH),
            tool_reply("wait_for_ci", "w41", branch=BRANCH),
            tool_reply("open_pr", "c3", branch=BRANCH, title="Fix zod v4", body="b"),
            tool_reply("finish", "c4", status="succeeded", summary="fixed"),
        ],
        advisor=advisor,
    )
    _post(failing_renovate_suite(sha=world.sha), "check_suite")
    assert _result(world.job_id)["status"] == "succeeded"
    assert advisor.requests == []


# --- D-30: official migration guide and work order -----------------------------------------------


def _api_lookup(call_id: str, symbol: str) -> LLMResponse:
    # tool_reply's own first parameter is called name, like api_lookup's argument
    call = ToolCall(id=call_id, name="api_lookup", arguments={"name": symbol})
    return LLMResponse(provider="fake", model="fake-model", tool_calls=[call])


ZOD_GUIDE = """# Migration guide

## `ZodError`

### drops `.errors`

This API was an alias for `.issues` in Zod v3 but has been removed. Use `.issues` instead.

## `z.object()`

### drops `.deepPartial()`

There is no direct alternative to this API.
"""


def test_work_order_from_the_official_guide_reaches_the_agent_and_its_tools(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("UPGRADE_ITEM_PHASE", "1")  # off by default (D-39)
    monkeypatch.setenv("CI_START_GRACE_S", "1")
    get_settings.cache_clear()
    url = GUIDE_OVERRIDES[("zod", 4)].url
    world.docs.pages[url] = ZOD_GUIDE
    world.sandbox.repo_files["node_modules/zod/index.d.ts"] = (
        "/** All issues. */\n  issues: ZodIssue[];\n"
    )
    fake = _script(
        [
            # item phase (D-37): one check group (2 turns), the `.errors` line the guide names
            LLMResponse(
                provider="fake",
                model="fake-model",
                tool_calls=[
                    ToolCall(id="c1", name="read_guide", arguments={"section": 2}),
                    ToolCall(id="c2", name="api_lookup", arguments={"name": "issues"}),
                    ToolCall(
                        id="c3",
                        name="replace_in_file",
                        arguments={
                            "path": "src/errors.ts",
                            "old_text": "err.errors",
                            "new_text": "err.issues",
                        },
                    ),
                ],
            ),
            tool_reply("resolve_item", "c4", status="done", reason="uses .issues now"),
            # clean-up loop
            tool_reply("read_guide", "c5", section=99),
            tool_reply("run_tests", "t41"),
            tool_reply("git_push", "c6", branch=BRANCH),
            tool_reply("wait_for_ci", "c7", branch=BRANCH),
            tool_reply("open_pr", "c8", branch=BRANCH, title="Fix zod v4", body="b"),
            tool_reply("finish", "c9", status="succeeded", summary="fixed"),
        ]
    )
    _post(failing_renovate_suite(sha=world.sha), "check_suite")
    assert _result(world.job_id)["status"] == "succeeded"

    assert world.docs.asked == [url]  # fetched once: the knowledge step and read_guide share it
    audit = list_audit(world.job_id)
    knowledge = next(r for r in audit if r.action == "knowledge")
    assert knowledge.actor == "system" and knowledge.result is not None
    assert "1 guide(s), 4 sections" in knowledge.result
    assert f"sources: {url} sha256:" in knowledge.result  # what the agent was told, and from where

    item = [str(m.content) for m in fake.requests[0].messages]
    assert item[0].startswith("You are fixing one group of related items")
    assert "Group: [2] `ZodError` > drops `.errors`" in item[1]
    assert "src/errors.ts:1 uses an API the guide says changed" in item[1]
    assert "[2] This API was an alias for `.issues` in Zod v3" in item[1]  # the guide, verbatim
    assert "   1  for (const issue of err.errors) {}" in item[1]  # the current lines, numbered
    group = next(r for r in audit if r.action == "item_group")
    assert group.result is not None and group.result.startswith("resolved after 2 turn(s)")
    assert [r.actor for r in audit if r.action == "item_check"] == ["system"]

    cleanup = str(fake.requests[2].messages[0].content) + str(fake.requests[2].messages[1].content)
    assert (
        "Item phase: Warden walked the work order group by group; 1 of 1 groups resolved" in cleanup
    )
    assert "Work order. Warden matched" not in cleanup  # the loop gets the summary, not the list

    tool_text = [str(m.content) for r in fake.requests for m in r.messages if m.role == "tool"]
    assert any(
        "Official migration guide section [2]" in t and "Use `.issues`" in t for t in tool_text
    )
    assert any("zod/index.d.ts:2:  issues: ZodIssue[];" in t for t in tool_text)
    assert any("/** All issues. */" in t for t in tool_text)  # context above the declaration
    assert any("no section 99" in t for t in tool_text)
    pr = next(p for p in world.github.pulls.values() if p["head"]["ref"] == BRANCH)
    assert "1 of 1 work-order groups resolved item by item" in pr["body"]


def test_by_default_the_work_order_goes_to_the_loop_without_an_item_phase(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    # D-39: the item phase is off unless UPGRADE_ITEM_PHASE is set
    monkeypatch.setenv("CI_START_GRACE_S", "1")
    get_settings.cache_clear()
    world.docs.pages[GUIDE_OVERRIDES[("zod", 4)].url] = ZOD_GUIDE
    fake = _script(
        [
            tool_reply(
                "replace_in_file",
                "c1",
                path="src/errors.ts",
                old_text="err.errors",
                new_text="err.issues",
            ),
            tool_reply("run_tests", "t41"),
            tool_reply("git_push", "c2", branch=BRANCH),
            tool_reply("wait_for_ci", "c3", branch=BRANCH),
            tool_reply("open_pr", "c4", branch=BRANCH, title="Fix zod v4", body="b"),
            tool_reply("finish", "c5", status="succeeded", summary="fixed"),
        ]
    )
    _post(failing_renovate_suite(sha=world.sha), "check_suite")
    assert _result(world.job_id)["status"] == "succeeded"

    first = str(fake.requests[0].messages[0].content) + str(fake.requests[0].messages[1].content)
    assert "Work order. Warden matched" in first and "drops `.errors`" in first
    assert "one group of related items" not in first
    audit = list_audit(world.job_id)
    assert not [r for r in audit if r.action in ("item_group", "item_check")]
    assert [r.action for r in audit if r.action == "api_lookup"] == []  # no automatic lookups


def test_no_guide_still_gives_a_work_order_and_api_lookup_reports_a_missing_name(
    world: World,
) -> None:
    fake = _script(
        [
            _api_lookup("c1", "deepPartial"),
            tool_reply("read_guide", "c2", section=0),
            tool_reply("finish", "c3", status="failed", summary="stopped"),
        ]
    )
    _post(failing_renovate_suite(sha=world.sha), "check_suite")
    assert _result(world.job_id)["status"] == "failed"
    brief = str(fake.requests[0].messages[0].content) + str(fake.requests[0].messages[1].content)
    assert "No official migration guide was found for this upgrade" in brief
    tool_text = [str(m.content) for m in fake.requests[2].messages if m.role == "tool"]
    assert any("no declaration of deepPartial" in t for t in tool_text)
    assert any("No official migration guide was found" in t for t in tool_text)
    # D-58: a usage map that cannot be built is on the timeline and never stops the job
    row = next(r for r in list_audit(world.job_id) if r.action == "usage")
    assert row.result is not None and row.result.startswith("skipped: ToolError")
    assert "Where this project uses" not in brief


def test_the_usage_map_reaches_the_brief_without_a_guide_or_a_compile_error(world: World) -> None:
    """D-58: chokidar 5 compiled and had no guide, so the agent was told of no place to look."""
    world.sandbox.usage = {
        "analysed": True,
        "sites": [
            {"file": "src/errors.ts", "line": 1, "start": 1, "end": 1, "kind": "use", "name": "z"}
        ],
        "code": {"src/errors.ts": {"1": "for (const issue of err.errors) {}"}},
        "sizes": {"src/errors.ts": 1},
        "configs": ["package.json"],
    }
    fake = _script([tool_reply("finish", "c1", status="failed", summary="stopped")])
    _post(failing_renovate_suite(sha=world.sha), "check_suite")
    assert _result(world.job_id)["status"] == "failed"
    assert world.sandbox.usage_requests == [["zod"]]
    brief = str(fake.requests[0].messages[1].content)  # the brief: never summarised away
    assert "Where this project uses zod" in brief
    assert "    1| for (const issue of err.errors) {}" in brief
    row = next(r for r in list_audit(world.job_id) if r.action == "usage")
    assert row.actor == "system" and (row.result or "").startswith("1 uses in 1 files")


# --- D-59: undeclared packages, what changed in the package --------------------------------------


def test_a_push_waits_until_a_newly_imported_package_is_declared(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Practice run of 2026-12-23: a fix passed tests and CI and crashed for anyone who installed
    the project, because it required a package only a development tool brought in."""
    monkeypatch.setenv("CI_START_GRACE_S", "1")
    get_settings.cache_clear()
    world.sandbox.hoisted = {"globlib": "3.1.2", "zod": "4.0.0"}
    code = "import {z} from 'zod';\nconst glob = require('globlib');\nx = err.issues\n"
    manifest = '{"name": "demo", "dependencies": {"zod": "^4.0.0", "globlib": "^3.1.2"}}'
    world.github.files[world.sha] = {
        "package.json": '{"name": "demo", "dependencies": {"zod": "^4.0.0"}}'
    }
    fake = _script(
        [
            tool_reply("write_file", "c1", path="src/errors.ts", content=code),
            tool_reply("run_tests", "t1"),
            tool_reply("git_push", "c2", branch=BRANCH),  # refused
            tool_reply("write_file", "c3", path="package.json", content=manifest),
            tool_reply("run_tests", "t2"),
            tool_reply("git_push", "c4", branch=BRANCH),
            tool_reply("wait_for_ci", "c5", branch=BRANCH),
            tool_reply("open_pr", "c6", branch=BRANCH, title="Fix zod v4", body="b"),
            tool_reply("finish", "c7", status="succeeded", summary="fixed"),
        ]
    )
    _post(failing_renovate_suite(sha=world.sha), "check_suite")
    assert _result(world.job_id)["status"] == "succeeded"
    refused = [str(m.content) for m in fake.requests[3].messages if m.role == "tool"][-1]
    assert refused.startswith("error: not pushed: the code now imports packages")
    assert 'src/errors.ts imports globlib: add "globlib": "^3.1.2"' in refused
    assert "zod" not in refused.split("normally:")[1].split("Either")[0]  # listed already
    pushes = [r for r in list_audit(world.job_id) if r.action == "git_push"]
    assert [(p.result or "")[:5] for p in pushes] == ["error", "ok: p"]


def test_a_push_waits_when_a_package_still_in_use_was_taken_out(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("CI_START_GRACE_S", "1")
    get_settings.cache_clear()
    world.sandbox.repo_files["src/app.ts"] = "import {z} from 'zod/v4';\n"
    before = '{"name": "demo", "dependencies": {"zod": "^4.0.0"}}'
    world.github.files[world.sha] = {"package.json": before}
    swapped = '{"name": "demo", "dependencies": {"zod-extra": "^1.0.0"}}'
    added = '{"name": "demo", "dependencies": {"zod": "^4.0.0", "zod-extra": "^1.0.0"}}'
    fake = _script(
        [
            tool_reply("write_file", "c1", path="src/errors.ts", content="x = err.issues\n"),
            tool_reply("write_file", "c2", path="package.json", content=swapped),
            tool_reply("run_tests", "t1"),
            tool_reply("git_push", "c3", branch=BRANCH),  # refused
            tool_reply("write_file", "c4", path="package.json", content=added),
            tool_reply("run_tests", "t2"),
            tool_reply("git_push", "c5", branch=BRANCH),
            tool_reply("wait_for_ci", "c6", branch=BRANCH),
            tool_reply("open_pr", "c7", branch=BRANCH, title="Fix zod v4", body="b"),
            tool_reply("finish", "c8", status="succeeded", summary="fixed"),
        ]
    )
    _post(failing_renovate_suite(sha=world.sha), "check_suite")
    assert _result(world.job_id)["status"] == "succeeded"
    refused = [str(m.content) for m in fake.requests[4].messages if m.role == "tool"][-1]
    assert 'zod, still imported by src/app.ts: put back "zod": "^4.0.0"' in refused


def test_nobody_is_asked_to_approve_work_that_does_not_pass(world: World) -> None:
    """D-60: a run whose tests and CI had failed waited hours for a person, whose yes Warden would
    then have refused."""
    world.github.files["main"] = {".warden/policy.yaml": DEMO_POLICY}
    fake = _script(
        [
            tool_reply("write_file", "c1", path="src/errors.ts", content="x = err.errors\n"),
            tool_reply("run_tests", "t1"),  # fails
            tool_reply("git_push", "c2", branch=BRANCH),
            tool_reply("open_pr", "c3", branch=BRANCH, title="Fix zod v4", body="b"),
            tool_reply("finish", "c4", status="failed", summary="stopped"),
        ]
    )
    _post(failing_renovate_suite(sha=world.sha), "check_suite")
    assert _result(world.job_id)["status"] == "failed"
    assert approvals_db.for_job(world.job_id) == []
    # D-66: it does not even leave the sandbox
    told = [str(m.content) for m in fake.requests[3].messages if m.role == "tool"][-1]
    assert "not pushed: Warden installed exactly these files" in told and "`npm test` fails" in told
    assert world.github.count("commits") == 0
    row = next(r for r in list_audit(world.job_id) if r.action == "open_pr")
    assert row.decision is None and "has not been pushed" in (row.result or "")


def _with_checks(world: World) -> None:
    """D-66: a project whose old version passes lint and build here, and not its type check."""
    scripts = '"scripts": {"lint": "eslint .", "typecheck": "vue-tsc", "build": "ncc build x"}'
    manifest = '{"name": "demo", "main": "dist/index.js", ' + scripts + "}"
    world.sandbox.repo_files |= {"package.json": manifest, "dist/index.js": "old build"}
    world.sandbox.old_files = dict(world.sandbox.repo_files)
    world.sandbox.old_failing = {"typecheck"}
    world.sandbox.rebuilt = ["dist/index.js"]


def test_a_build_that_worked_before_has_to_work_before_anything_is_pushed(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    """D-66: live run of 2026-12-29: 15 of 15 tests and CI passed, and the build was broken."""
    monkeypatch.setenv("CI_START_GRACE_S", "1")
    monkeypatch.setenv("UPGRADE_BEHAVIOUR_SNAPSHOT", "0")  # its probe is a request of its own
    get_settings.cache_clear()
    _with_checks(world)
    world.sandbox.script_needs = {"build": ("src/errors.ts", "type: module")}
    world.sandbox.command_result = (1, "TS1479")
    half, whole = "x = err.issues\n", "x = err.issues  // type: module\n"
    fake = _script(
        [
            tool_reply("write_file", "c1", path="src/errors.ts", content=half),
            tool_reply("run_tests", "c2"),  # the tests pass, the build does not
            tool_reply("git_push", "c3", branch=BRANCH),  # refused
            tool_reply("run_command", "c4", command="npm run build"),
            tool_reply("write_file", "c5", path="src/errors.ts", content=whole),
            tool_reply("git_push", "c6", branch=BRANCH),  # tested by the push itself
            tool_reply("wait_for_ci", "c7", branch=BRANCH),
            tool_reply("open_pr", "c8", branch=BRANCH, title="Fix zod v4", body="b"),
            tool_reply("finish", "c9", status="succeeded", summary="fixed"),
        ]
    )
    _post(failing_renovate_suite(sha=world.sha), "check_suite")
    result = _result(world.job_id)
    assert result["status"] == "succeeded", result
    said = [str(m.content) for m in fake.requests[-1].messages if m.role == "tool"]
    assert said[1].startswith("FAILED: the tests pass, but 1 check that passed before")
    assert "--- npm run build (exit code 1)" in said[1]
    assert "error: not pushed:" in said[2] and "`npm run build` fails" in said[2]
    assert said[3].startswith("$ npm run build\nexit code 1")
    assert "checked first in a clean checkout (lint, build, tests)" in said[5]
    assert world.github.count("commits") == 1
    body = next(p for p in world.github.pulls.values() if p["head"]["ref"] == BRANCH)["body"]
    assert "Passed on the old version and pass now: lint, build" in body
    assert "typecheck (exit code 1)" in body
    assert "build output is kept in git" in body and "`dist/index.js`" in body
    noted = next(r for r in list_audit(world.job_id) if r.action == "old_checks")
    assert (noted.result or "").startswith("pass on the old version: lint, build; left out: typech")


def test_a_program_that_no_longer_starts_holds_the_push_once_and_is_in_the_pull_request(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    """D-66: two repairs of the same live case built, passed every test, and then did nothing."""
    monkeypatch.setenv("CI_START_GRACE_S", "1")
    monkeypatch.setenv("UPGRADE_BEHAVIOUR_SNAPSHOT", "0")  # its probe is a request of its own
    get_settings.cache_clear()
    _with_checks(world)
    world.sandbox.starts = lambda which: (1, "input required") if which == "old" else (0, "")
    fake = _script(
        [
            tool_reply("write_file", "c1", path="src/errors.ts", content="x = err.issues\n"),
            tool_reply("run_tests", "c2"),
            tool_reply("git_push", "c3", branch=BRANCH),  # held once
            tool_reply("git_push", "c4", branch=BRANCH),
            tool_reply("wait_for_ci", "c5", branch=BRANCH),
            tool_reply("open_pr", "c6", branch=BRANCH, title="Fix zod v4", body="b"),
            tool_reply("finish", "c7", status="succeeded", summary="fixed"),
        ]
    )
    _post(failing_renovate_suite(sha=world.sha), "check_suite")
    assert _result(world.job_id)["status"] == "succeeded"
    said = [str(m.content) for m in fake.requests[-1].messages if m.role == "tool"]
    assert said[2].startswith("error: not pushed yet: the project starts differently")
    assert "now it ended with exit code 0 and printed nothing" in said[2]
    assert said[3].startswith("pushed") and world.sandbox.clean_installs == 1  # same files
    body = next(p for p in world.github.pulls.values() if p["head"]["ref"] == BRANCH)["body"]
    assert "the project starts differently" in body.split("## What changed")[0]


def test_only_an_admins_job_may_run_on_the_other_model(monkeypatch: pytest.MonkeyPatch) -> None:
    row = UpgradeJob(repo="o/r", repo_id=None, installation_id=1)
    admins = {"yes": False}

    def admin_repo(repo_id: int | None, installation_id: int) -> bool:
        return admins["yes"]

    monkeypatch.setattr(upgrade.capacity, "admin_repo", admin_repo)
    assert upgrade.provider_for(row) == "gemini"
    monkeypatch.setenv("UPGRADE_PROVIDER", "openrouter")
    get_settings.cache_clear()
    assert upgrade.provider_for(row) == "gemini"
    admins["yes"] = True
    assert upgrade.provider_for(row) == "openrouter"
    get_settings.cache_clear()


def test_what_changed_in_the_package_comes_before_the_usage_map(world: World) -> None:
    world.sandbox.usage = {
        "analysed": True,
        "sites": [],
        "configs": ["package.json"],
        "names": [["zod", "ZodError"], ["zod/lib", "util"], ["zod", "ZodError"]],
    }
    world.sandbox.package_changes = {
        "runner": "jest",
        "packages": [
            {
                "package": "zod",
                "old_version": "3.25.0",
                "version": "4.0.0",
                "load": "none",
                "old_load": "commonjs",
                "used_gone": ["ZodError"],
                "exports_gone": ["ZodError"],
            }
        ],
    }
    fake = _script([tool_reply("finish", "c1", status="failed", summary="stopped")])
    _post(failing_renovate_suite(sha=world.sha), "check_suite")
    assert _result(world.job_id)["status"] == "failed"
    assert world.sandbox.changes_requests == [
        {
            "packages": ["zod"],
            "names": {"zod": ["ZodError"], "zod/lib": ["util"]},
            "old": "/home/user/old",
        }
    ]
    brief = str(fake.requests[0].messages[1].content)
    assert "zod 3.25.0 to 4.0.0:" in brief
    assert "no entry point for require() (the old version did)" in brief
    assert brief.index("What changed in the package itself") < brief.index("imports zod directly")
    row = next(r for r in list_audit(world.job_id) if r.action == "package_changes")
    assert (row.result or "").startswith("zod 3.25.0 -> 4.0.0: require finds none (was commonjs)")


# --- D-36: codemod rewrites in the work order, the push hold, silencing edits ---------------------

D31_GUIDE = """# Migration guide

## Error customization

### drops `invalid_type_error`

Use the `error` param instead.

```diff
-z.number({ invalid_type_error: "Not a number" })
+z.number({ error: "Not a number" })
```
"""


def test_codemod_rewrite_is_flagged_the_first_push_is_held_once_and_silencing_is_refused(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("UPGRADE_ITEM_PHASE", "1")  # off by default (D-39)
    monkeypatch.setenv("CI_START_GRACE_S", "1")
    get_settings.cache_clear()
    world.docs.pages[GUIDE_OVERRIDES[("zod", 4)].url] = D31_GUIDE
    world.sandbox.repo_files["src/profile.ts"] = (
        'age: z.number({ invalid_type_error: "Age must be a number" }),\n'
    )
    world.sandbox.codemod_edits = {
        "src/errors.ts": "x = err.issues\n",
        "src/profile.ts": "age: z.int(),\n",  # the codemod dropped the custom message
    }
    fake = _script(
        [
            # item phase: the codemod rewrite's group; the model tries to silence, then gives up
            tool_reply(
                "replace_in_file",
                "c1",
                path="src/errors.ts",
                old_text="x = err.issues",
                new_text="x = err.issues as any",
            ),
            tool_reply("resolve_item", "c2", status="give_up", reason="not sure"),
            # clean-up loop: the unresolved group's line holds the first push once
            tool_reply("git_push", "c3", branch=BRANCH),
            tool_reply("run_tests", "t41"),
            tool_reply("git_push", "c4", branch=BRANCH),
            tool_reply("wait_for_ci", "c5", branch=BRANCH),
            tool_reply("open_pr", "c6", branch=BRANCH, title="Fix zod v4", body="b"),
            tool_reply("finish", "c7", status="succeeded", summary="fixed"),
        ]
    )
    _post(failing_renovate_suite(sha=world.sha), "check_suite")
    assert _result(world.job_id)["status"] == "succeeded"

    group_prompt = str(fake.requests[0].messages[1].content)
    assert (
        'the codemod rewrote `age: z.number({ invalid_type_error: "Age must be a number" }),` '
        "as `age: z.int(),`" in group_prompt
    )
    assert '+z.number({ error: "Not a number" })' in group_prompt  # the guide's own example
    knowledge = next(r for r in list_audit(world.job_id) if r.action == "knowledge")
    assert knowledge.result is not None and "(1 held at the first push)" in knowledge.result

    item_tools = [str(m.content) for m in fake.requests[1].messages if m.role == "tool"]
    assert item_tools[0].startswith("error: edit to src/errors.ts rejected: it adds `as any`")
    cleanup = str(fake.requests[2].messages[1].content)
    assert "0 of 1 groups resolved" in cleanup and "(unresolved: not sure)" in cleanup
    tool_text = [str(m.content) for m in fake.requests[-1].messages if m.role == "tool"]
    assert tool_text[0].startswith("error: not pushed yet: the work order flagged these 1 line(s)")
    assert "- src/profile.ts: age: z.int()," in tool_text[0]
    assert tool_text[2].startswith("pushed")  # the second push goes through
    tree = world.github.trees[world.github.commits[world.github.refs[BRANCH]]["tree"]]
    assert tree["src/errors.ts"] == "x = err.issues\n"  # the silencing edit never landed


# --- D-37: the item phase on a compiler error -----------------------------------------------------


def test_item_phase_checks_each_edit_and_decides_when_a_group_is_done(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("UPGRADE_ITEM_PHASE", "1")  # off by default (D-39)
    monkeypatch.setenv("CI_START_GRACE_S", "1")
    get_settings.cache_clear()
    world.docs.pages[GUIDE_OVERRIDES[("zod", 4)].url] = ZOD_GUIDE
    world.sandbox.ts_errors["src/errors.ts"] = (
        "src/errors.ts(1,26): error TS2339: Property 'errors' does not exist on type "
        "'ZodError<unknown>'."
    )
    stray = ToolCall(id="c1a", name="git_push", arguments={"branch": BRANCH})
    stale = ToolCall(
        id="c1b",
        name="replace_in_file",
        arguments={"path": "src/errors.ts", "old_text": "err.errorz", "new_text": "err.issues"},
    )
    fake = _script(
        [
            LLMResponse(provider="fake", model="fake-model", tool_calls=[stray, stale]),
            tool_reply("resolve_item", "c2", status="done", reason="fixed, I think"),
            tool_reply(
                "replace_in_file",
                "c3",
                path="src/errors.ts",
                old_text="err.errors",
                new_text="err.issues",
            ),
            # the error is gone, so Warden resolved the group itself; the clean-up loop follows
            tool_reply("run_tests", "t41"),
            tool_reply("git_push", "c4", branch=BRANCH),
            tool_reply("wait_for_ci", "c5", branch=BRANCH),
            tool_reply("open_pr", "c6", branch=BRANCH, title="Fix zod v4", body="b"),
            tool_reply("finish", "c7", status="succeeded", summary="fixed"),
        ]
    )
    _post(failing_renovate_suite(sha=world.sha), "check_suite")
    assert _result(world.job_id)["status"] == "succeeded"

    group_prompt = str(fake.requests[0].messages[1].content)
    assert "src/errors.ts:1 error TS2339 Property 'errors' does not exist" in group_prompt
    turn1 = [str(m.content) for m in fake.requests[1].messages if m.role == "tool"]
    assert turn1[0].startswith("error: git_push is not available while fixing a work-order group")
    assert "The file may have changed" in turn1[1]  # a stale edit gets the current lines back
    assert "   1  for (const issue of err.errors) {}" in turn1[1]
    turn2 = [str(m.content) for m in fake.requests[2].messages if m.role == "user"]
    assert any(t.startswith("Not resolved yet; these remain:") for t in turn2)

    audit = list_audit(world.job_id)
    group = next(r for r in audit if r.action == "item_group")
    assert group.result is not None and group.result.startswith("resolved after 3 turn(s)")
    assert "(errors gone)" in group.result
    assert sum(1 for r in audit if r.action == "item_check") == 1  # one check per successful edit
    assert sum(1 for r in audit if r.action == "git_push") == 1  # the stray push never ran
    pr = next(p for p in world.github.pulls.values() if p["head"]["ref"] == BRANCH)
    assert "1 of 1 work-order groups resolved item by item" in pr["body"]


# --- D-40: behaviour snapshot ---------------------------------------------------------------------

PROBE_REPLY = """Here is the probe.
```ts
import { record } from "./record.mts";
import { summarize } from "../src/errors";

export async function probe(): Promise<void> {
  const report = summarize();
  await record("summary", () => report);
  await record("stable", () => 1);
}
```"""


def test_behaviour_snapshot_shows_a_silent_break_and_holds_the_push_until_it_behaves(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    # The visible tests pass on the new version: the snapshot is the only signal.
    monkeypatch.setenv("CI_START_GRACE_S", "1")
    get_settings.cache_clear()
    world.sandbox.expectations = {}
    world.sandbox.old_files = dict(FILES)

    def outputs(where: str, repo: dict[str, str]) -> dict[str, object]:
        fixed = "err.issues" in repo.get("src/errors.ts", "")
        summary: object = (
            {"problems": 2}
            if where == "old" or fixed
            else {"<thrown>": {"name": "TypeError", "message": "err.errors is not iterable"}}
        )
        return {"summary": summary, "stable": 1}

    world.sandbox.probe_outputs = outputs
    fake = _script(
        [
            LLMResponse(provider="fake", model="fake-model", text=PROBE_REPLY),
            tool_reply("git_push", "c1", branch=BRANCH),  # held: a probe still differs
            tool_reply("write_file", "c2", path="src/errors.ts", content="x = err.issues\n"),
            tool_reply("check_behaviour", "c3"),
            tool_reply("run_tests", "t41"),
            tool_reply("git_push", "c4", branch=BRANCH),
            tool_reply("wait_for_ci", "c5", branch=BRANCH),
            tool_reply("open_pr", "c6", branch=BRANCH, title="Fix zod v4", body="b"),
            tool_reply("finish", "c7", status="succeeded", summary="fixed"),
        ]
    )
    _post(failing_renovate_suite(sha=world.sha), "check_suite")
    assert _result(world.job_id)["status"] == "succeeded"

    # one probe request from the old source, then old twice, new once (and later rechecks)
    asked = str(fake.requests[0].messages[1].content)
    assert "export\n`async function probe(): Promise<void>`" in asked
    assert "--- src/errors.ts\nfor (const issue of err.errors) {}" in asked
    assert world.sandbox.probe_runs[:3] == ["old", "old", "new"]
    assert 'const { summarize } = (await load("../src/errors"));' in world.sandbox.probes[0]
    assert "  const report = lazy(() => summarize());" in world.sandbox.probes[0]

    audit = list_audit(world.job_id)
    snap = next(r for r in audit if r.action == "behaviour")
    assert snap.result == "2 probes, 0 nondeterministic, 1 behave differently: summary"
    brief = str(fake.requests[1].messages[0].content) + str(fake.requests[1].messages[1].content)
    assert (
        "Behaviour snapshot. Warden ran 2 probes" in brief and "1 now behave differently" in brief
    )
    assert "TypeError: err.errors is not iterable" in brief
    assert "check_behaviour" in {t.name for t in fake.requests[1].tools}

    first_push = next(r.result or "" for r in audit if r.action == "git_push")
    assert first_push.startswith("error: not pushed yet: 1 of 2 probes still behave differently")
    check = next(r.result or "" for r in audit if r.action == "check_behaviour")
    assert check.startswith("ok: All 2 probes behave as they did on the old version.")
    row = upgrade_db.get_upgrade_job(world.job_id)
    assert row is not None and row.behaviour_probe is not None and row.behaviour_baseline
    pushed = upgrade_db.latest_push(world.job_id, BRANCH)
    tree = world.github.trees[world.github.commits[str(pushed)]["tree"]]
    assert not any(p.startswith(".warden-probe") for p in tree)  # probes are never pushed


def test_no_old_version_means_no_snapshot_and_no_probe_request(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("CI_START_GRACE_S", "1")  # D-41: open_pr needs a CI answer
    get_settings.cache_clear()
    # The fake sandbox cannot check out an old version here: the job goes on without a snapshot.
    fake = _script(
        [
            tool_reply("write_file", "c1", path="src/errors.ts", content="x = err.issues\n"),
            tool_reply("run_tests", "t41"),
            tool_reply("git_push", "c2", branch=BRANCH),
            tool_reply("wait_for_ci", "w41", branch=BRANCH),
            tool_reply("open_pr", "c3", branch=BRANCH, title="Fix zod v4", body="b"),
            tool_reply("finish", "c4", status="succeeded", summary="fixed"),
        ]
    )
    _post(failing_renovate_suite(sha=world.sha), "check_suite")
    assert _result(world.job_id)["status"] == "succeeded"
    snap = next(r for r in list_audit(world.job_id) if r.action == "behaviour")
    assert snap.result is not None and snap.result.startswith("skipped: ToolError: old version")
    assert "check_behaviour" not in {t.name for t in fake.requests[0].tools}
    assert world.sandbox.probe_runs == []


# --- D-41: only a working upgrade reaches the user ------------------------------------------------


def test_no_pr_without_a_working_upgrade_and_no_success_without_a_pr(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("AGENT_MAX_STEPS", "8")  # the wrap-up notice comes with 6 steps left
    get_settings.cache_clear()
    fake = _script(
        [
            tool_reply("write_file", "c1", path="src/errors.ts", content="x = err.problems\n"),
            tool_reply("git_push", "c2", branch=BRANCH),  # pushed without a passing run_tests
            tool_reply("open_pr", "c3", branch=BRANCH, title="Fix zod v4", body="b"),
            tool_reply("finish", "c4", status="succeeded", summary="done"),  # no PR: refused
            tool_reply("finish", "c5", status="failed", summary="could not verify in time"),
        ]
    )
    _post(failing_renovate_suite(sha=world.sha), "check_suite")
    result = _result(world.job_id)
    assert result["status"] == "failed"
    assert world.github.count("pulls") == world.github.count("commits") == 0  # nothing unproven
    # D-64: Warden ran the tests the agent never ran, and they fail
    tests = [r for r in list_audit(world.job_id) if r.action == "run_tests"]
    assert [r.actor for r in tests] == ["system"] and "FAILED" in (tests[0].result or "")

    audit = {r.action: r.result or "" for r in list_audit(world.job_id) if r.actor == "agent"}
    assert audit["git_push"].startswith("error: not pushed: Warden installed exactly these files")
    assert audit["open_pr"].startswith(f"error: branch {BRANCH} has not been pushed")
    finishes = [r.result for r in list_audit(world.job_id) if r.action == "finish"]
    assert finishes[0] is not None and "has not opened a pull request yet" in finishes[0]
    # the push was refused, so the request at 6 steps left carries the wrap-up notice
    assert any("steps left and nothing pushed" in str(m.content) for m in fake.requests[2].messages)


def test_the_wrap_up_notice_comes_when_nothing_is_pushed_near_the_cap(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("AGENT_MAX_STEPS", "8")
    get_settings.cache_clear()
    fake = _script(
        [
            tool_reply("read_file", "c1", path="src/errors.ts"),
            tool_reply("search_code", "c2", query="errors"),
            tool_reply("finish", "c3", status="failed", summary="ran out of steps"),
        ]
    )
    _post(failing_renovate_suite(sha=world.sha), "check_suite")
    assert _result(world.job_id)["status"] == "failed"
    third = " ".join(str(m.content) for m in fake.requests[2].messages)
    assert "Warden: 6 steps left and nothing pushed yet. If run_tests passes" in third
    assert "Warden opens a pull request only for a working upgrade" in third


# --- D-42: the last working state is delivered, never a broken one -------------------------------


def test_a_working_state_the_agent_later_broke_is_restored_and_delivered(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("CI_START_GRACE_S", "1")
    get_settings.cache_clear()
    _script(
        [
            tool_reply("write_file", "c1", path="src/errors.ts", content="x = err.issues\n"),
            tool_reply("run_tests", "c2"),  # passes: this is the last working state
            tool_reply("write_file", "c3", path="src/errors.ts", content="x = err.errors\n"),
            tool_reply("write_file", "c4", path="src/extra.ts", content="export {}\n"),
            tool_reply("run_tests", "c5"),  # fails again
            tool_reply("finish", "c6", status="failed", summary="ran out of ideas"),
        ]
    )
    _post(failing_renovate_suite(sha=world.sha), "check_suite")
    result = _result(world.job_id)
    assert result["status"] == "succeeded", result

    gh = world.github
    pushed = upgrade_db.latest_push(world.job_id, BRANCH)
    tree = gh.trees[gh.commits[str(pushed)]["tree"]]
    assert tree["src/errors.ts"] == "x = err.issues\n"  # the working version, not the broken one
    assert "src/extra.ts" not in tree  # written after the last pass: put back
    assert gh.count("pulls") == 1 and gh.count("comments") == 1
    body = next(p for p in gh.pulls.values() if p["head"]["ref"] == BRANCH)["body"]
    assert "Warden restored the job's last working state" in body

    audit = list_audit(world.job_id)
    actions = [r.action for r in audit if r.actor == "system"]
    tail = actions[actions.index("run_tests") :] if "run_tests" in actions else []
    assert tail == ["run_tests", "git_push", "wait_for_ci", "ci_result", "open_pr", "post_comment"]


def test_the_last_edits_get_their_test_run_when_the_steps_run_out(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    # live run of 2026-12-25: the edit that completed the fix was the job's 40th and last step
    monkeypatch.setenv("CI_START_GRACE_S", "1")
    monkeypatch.setenv("AGENT_MAX_STEPS", "3")
    monkeypatch.setenv("AGENT_STEP_CEILING", "3")
    get_settings.cache_clear()
    _script(
        [
            tool_reply("write_file", "c1", path="src/errors.ts", content="x = err.errors\n"),
            tool_reply("run_tests", "c2"),  # fails
            tool_reply("write_file", "c3", path="src/errors.ts", content="x = err.issues\n"),
        ]
    )
    _post(failing_renovate_suite(sha=world.sha), "check_suite")
    result = _result(world.job_id)
    assert result["status"] == "succeeded", result
    audit = [(r.actor, r.action) for r in list_audit(world.job_id) if r.action == "run_tests"]
    assert audit == [("agent", "run_tests"), ("system", "run_tests")]  # one, not two
    assert world.github.count("pulls") == 1


def test_passing_jest_tests_do_not_hide_a_node_that_cannot_load_the_package(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    """D-65: Jest converts the ES modules; the project's own code crashes on Node 18."""
    monkeypatch.setenv("CI_START_GRACE_S", "1")
    get_settings.cache_clear()
    manifest = '{"name": "demo", "engines": {"node": ">=18"}, "dependencies": {"zod": "^4.0.0"}}'
    raised = manifest.replace(">=18", ">=20.19.0")
    world.github.files[world.sha] = {"package.json": manifest}
    world.sandbox.expectations.clear()
    world.sandbox.esm_setup = {"packages": ["zod"], "files": {"jest.config.js": "x"}}
    fake = _script(
        [
            tool_reply("run_tests", "c1"),  # Warden sets Jest up: passes
            tool_reply("git_push", "c2", branch=BRANCH),  # refused
            tool_reply("write_file", "c3", path="package.json", content=raised),
            tool_reply("run_tests", "c4"),
            tool_reply("git_push", "c5", branch=BRANCH),
            tool_reply("wait_for_ci", "c6", branch=BRANCH),
            tool_reply("open_pr", "c7", branch=BRANCH, title="Fix zod v4", body="b"),
            tool_reply("finish", "c8", status="succeeded", summary="fixed"),
        ]
    )
    _post(failing_renovate_suite(sha=world.sha), "check_suite")
    result = _result(world.job_id)
    assert result["status"] == "succeeded", result
    said = [str(m.content) for m in fake.requests[-1].messages if m.role == "tool"]
    # Warden runs the tests before the agent starts, so the note is in the brief
    brief = "\n".join(str(m.content) for m in fake.requests[0].messages)
    assert "Warden set Jest up for them" in brief and "tests already pass" in brief
    assert said[0].startswith("PASSED")
    assert 'this project says it runs on Node ">=18"' in said[1] and "loads zod with" in said[1]
    body = next(p for p in world.github.pulls.values() if p["head"]["ref"] == BRANCH)["body"]
    top = body.split("## What changed")[0]
    assert "Check before merging: the Node version" in top
    assert 'from ">=18" to ">=20.19.0"' in top


def test_a_downgrade_by_another_road_is_not_pushed(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    # the lockfile or an override can hold the old version while package.json asks for the new one
    world.sandbox.hoisted = {"zod": "3.25.76"}
    fake = _script(
        [
            tool_reply("write_file", "c1", path="src/errors.ts", content="x = err.issues\n"),
            tool_reply("run_tests", "c2"),
            tool_reply("git_push", "c3", branch=BRANCH),
            tool_reply("finish", "c4", status="failed", summary="cannot keep the new version"),
        ]
    )
    _post(failing_renovate_suite(sha=world.sha), "check_suite")
    assert _result(world.job_id)["status"] == "failed"
    refused = [str(m.content) for m in fake.requests[3].messages if m.role == "tool"][-1]
    assert refused.startswith("error: not pushed: it undoes the upgrade this job is for")
    assert "zod would be at 3.25.76" in refused
    # and the wrap-up, which delivers the last passing state by itself, is refused the same way
    assert world.github.count("commits") == 0 and world.github.count("pulls") == 0


def test_no_working_state_means_no_pr(world: World) -> None:
    _script(
        [
            tool_reply("write_file", "c1", path="src/errors.ts", content="x = err.errors\n"),
            tool_reply("run_tests", "c2"),  # never passes
            tool_reply("finish", "c3", status="failed", summary="could not fix it"),
        ]
    )
    _post(failing_renovate_suite(sha=world.sha), "check_suite")
    assert _result(world.job_id)["status"] == "failed"
    assert world.github.count("pulls") == 0 and world.github.count("commits") == 0
    row = upgrade_db.get_upgrade_job(world.job_id)
    assert row is not None and row.green_files is None


def test_a_rejected_pr_is_final_and_the_wrap_up_does_not_ask_again(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    # D-42 fix (live run 29): after a person rejects the PR, the wrap-up must not restore the
    # working state and ask for the same PR again. Nor may the agent (live run of 2027-01-02).
    monkeypatch.setenv("WARDEN_API_KEY", "k" * 40)
    get_settings.cache_clear()
    world.github.files["main"] = {".warden/policy.yaml": DEMO_POLICY}
    fake = _script(
        [
            tool_reply("write_file", "c1", path="src/errors.ts", content="x = err.issues\n"),
            tool_reply("run_tests", "c2"),
            tool_reply("git_push", "c3", branch=BRANCH),
            tool_reply("wait_for_ci", "c4", branch=BRANCH),
            tool_reply("open_pr", "c5", branch=BRANCH, title="Fix zod v4", body="b"),
            tool_reply("open_pr", "c6", branch=BRANCH, title="Fix zod v4", body="b"),
        ]
    )
    _post(failing_renovate_suite(sha=world.sha), "check_suite")
    pushed = str(_wait_until(lambda: upgrade_db.latest_push(world.job_id, BRANCH)))
    _post(ci_result(pushed, BRANCH, "success", suite_id=time.time_ns()), "check_suite")
    _wait_until(lambda: approvals_db.pending(world.job_id))

    async def reject() -> httpx.Response:
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://test"
        ) as c:
            return await c.post(
                f"/jobs/{world.job_id}/reject",
                json={"by": "dev"},  # no note: a plain no (D-65)
                headers={"Authorization": f"Bearer {'k' * 40}"},
            )

    assert asyncio.run(reject()).json()["status"] == "rejected"
    result = _result(world.job_id)
    assert result["status"] == "failed" and result["reason"] == "dev rejected the pull request"
    assert len(fake.requests) == 5  # the agent is not asked what to do with a no
    assert world.github.count("pulls") == 0
    assert len(approvals_db.for_job(world.job_id)) == 1  # asked once, never again


def _decide(job_id: str, verdict: str, **body: str) -> None:
    async def send() -> httpx.Response:
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://test"
        ) as c:
            return await c.post(
                f"/jobs/{job_id}/{verdict}",
                json={"by": "dev", **body},
                headers={"Authorization": f"Bearer {'k' * 40}"},
            )

    assert asyncio.run(send()).status_code == 200


def _ci_passes_then_asks(world: World, asked: int) -> str:
    """CI succeeds on the newest push; waits until a person has been asked `asked` times."""

    def newest() -> str | None:
        sha = upgrade_db.latest_push(world.job_id, BRANCH)
        return sha if sha and world.github.count("commits") == asked else None

    pushed = str(_wait_until(newest, timeout_s=90))  # a whole round of agent steps
    _post(ci_result(pushed, BRANCH, "success", suite_id=time.time_ns()), "check_suite")
    _wait_until(lambda: len(approvals_db.for_job(world.job_id)) == asked, timeout_s=90)
    _wait_until(lambda: approvals_db.pending(world.job_id))
    return pushed


def test_a_rejection_with_a_note_is_worked_on_and_asked_again(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    """D-65: live run of 2026-12-26: the agent read the review note as a rule against the PR and
    gave up without an edit."""
    monkeypatch.setenv("WARDEN_API_KEY", "k" * 40)
    monkeypatch.setenv("AGENT_MAX_STEPS", "6")  # the job had used up its steps by then
    monkeypatch.setenv("AGENT_STEP_CEILING", "6")
    get_settings.cache_clear()
    policy = DEMO_POLICY.split("budget:")[0]  # a step cap of the policy would stay fixed
    world.github.files["main"] = {".warden/policy.yaml": policy}
    fixed = "x = err.issues  // and err.path\n"
    fake = _script(
        [
            tool_reply("write_file", "c1", path="src/errors.ts", content="x = err.issues\n"),
            tool_reply("run_tests", "c2"),
            tool_reply("git_push", "c3", branch=BRANCH),
            tool_reply("wait_for_ci", "c4", branch=BRANCH),
            tool_reply("open_pr", "c5", branch=BRANCH, title="Fix zod v4", body="b"),
            tool_reply("finish", "c6", status="failed", summary="rejected by the rules"),
            tool_reply("write_file", "c7", path="src/errors.ts", content=fixed),
            tool_reply("run_tests", "c8"),
            tool_reply("git_push", "c9", branch=BRANCH),
            tool_reply("wait_for_ci", "c10", branch=BRANCH),
            tool_reply("open_pr", "c11", branch=BRANCH, title="Fix zod v4", body="b"),
            tool_reply("finish", "c12", status="succeeded", summary="fixed"),
        ]
    )
    _post(failing_renovate_suite(sha=world.sha), "check_suite")
    _ci_passes_then_asks(world, 1)
    _decide(world.job_id, "reject", note="Keep err.path in the message.")
    _ci_passes_then_asks(world, 2)
    _decide(world.job_id, "approve")
    result = _result(world.job_id)
    assert result["status"] == "succeeded", result
    assert result["steps"] == 12  # past the cap of 6: a person asked for more work

    told = [str(m.content) for m in fake.requests[5].messages if m.role == "tool"][-1]
    assert "dev reviewed your work and asks for a change:\nKeep err.path in the message." in told
    assert "not a rule against the pull request" in told
    held = [str(m.content) for m in fake.requests[6].messages if m.role == "tool"][-1]
    assert "you have not edited anything since:\nKeep err.path" in held
    assert world.github.count("pulls") == 1


def test_a_review_the_agent_cannot_answer_ends_the_job_at_the_second_try(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("WARDEN_API_KEY", "k" * 40)
    get_settings.cache_clear()
    world.github.files["main"] = {".warden/policy.yaml": DEMO_POLICY}
    _script(
        [
            tool_reply("write_file", "c1", path="src/errors.ts", content="x = err.issues\n"),
            tool_reply("run_tests", "c2"),
            tool_reply("git_push", "c3", branch=BRANCH),
            tool_reply("wait_for_ci", "c4", branch=BRANCH),
            tool_reply("open_pr", "c5", branch=BRANCH, title="Fix zod v4", body="b"),
            tool_reply("finish", "c6", status="failed", summary="no"),  # held once
            tool_reply("finish", "c7", status="failed", summary="zod 4 has no such option"),
        ]
    )
    _post(failing_renovate_suite(sha=world.sha), "check_suite")
    _ci_passes_then_asks(world, 1)
    _decide(world.job_id, "reject", note="Use the strict option.")
    result = _result(world.job_id)
    assert result["status"] == "failed" and "no such option" in str(result["reason"])
    assert [r.action for r in list_audit(world.job_id)].count("give_up_held") == 1
    assert len(approvals_db.for_job(world.job_id)) == 1 and world.github.count("pulls") == 0


def test_the_plain_arm_fixes_pushes_and_stops_with_none_of_wardens_help(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    """D-46: with the flag on, an admin repo's new job runs the plain agent: no codemod or work
    order, no edit checks (a `@ts-ignore` edit is accepted), and it may finish without a PR."""
    monkeypatch.setenv("UPGRADE_PLAIN_ARM", "true")
    get_settings.cache_clear()
    silenced = "// @ts-ignore\nfor (const issue of err.issues) {}\n"
    _script(
        [
            tool_reply("run_tests", "c1"),
            tool_reply("write_file", "c2", path="src/errors.ts", content=silenced),
            tool_reply("run_tests", "c3"),
            tool_reply("git_push", "c4", branch=BRANCH),
            tool_reply("finish", "c5", status="succeeded", summary="tests pass"),
        ]
    )
    assert (
        _post(failing_renovate_suite(sha=world.sha), "check_suite")["result"] == "upgrade_started"
    )
    result = _result(world.job_id)
    assert result["status"] == "succeeded", result

    row = upgrade_db.get_upgrade_job(world.job_id)
    assert row is not None and row.arm == "plain"
    gh = world.github
    assert (gh.count("commits"), gh.count("pulls")) == (1, 0)  # pushed, no pull request
    pushed = upgrade_db.latest_push(world.job_id, BRANCH)
    assert pushed is not None and gh.trees[gh.commits[pushed]["tree"]]["src/errors.ts"] == silenced
    actions = [r.action for r in list_audit(world.job_id)]
    assert "codemod" not in actions and "behaviour" not in actions
    assert world.sandbox.format_runs == []  # D-56: no formatting on the plain arm
    writes = [r for r in list_audit(world.job_id) if r.action == "write_file"]
    assert writes and writes[0].decision == "allow" and "wrote" in (writes[0].result or "")


def test_the_plain_arm_never_reaches_a_users_repo(monkeypatch: pytest.MonkeyPatch) -> None:
    """D-46: the flag only changes jobs on admin (or allowlisted) repos."""
    monkeypatch.setenv("UPGRADE_PLAIN_ARM", "true")
    monkeypatch.setenv("REPO_ALLOWLIST", "")
    get_settings.cache_clear()
    try:

        def not_admin(repo_id: int | None, installation_id: int) -> bool:
            return False

        def admin(repo_id: int | None, installation_id: int) -> bool:
            return True

        monkeypatch.setattr(capacity, "admin_repo", not_admin)
        assert upgrade.arm_for("someone/app", 1, 2) == "warden"
        monkeypatch.setattr(capacity, "admin_repo", admin)
        assert upgrade.arm_for("adityaxxz/warden-demo-zod", 1, 2) == "plain"
        monkeypatch.setenv("UPGRADE_PLAIN_ARM", "false")
        get_settings.cache_clear()
        assert upgrade.arm_for("adityaxxz/warden-demo-zod", 1, 2) == "warden"
    finally:
        get_settings.cache_clear()


# --- D-47 amendment: an eval repository's policy denies open_pr; a proven push is delivery -------

EVAL_POLICY = (
    Path(__file__).resolve().parents[3] / "evals" / "policies" / "upgrade-eval.yaml"
).read_text(encoding="utf-8")


def test_where_the_policy_denies_prs_a_proven_push_is_delivery(world: World) -> None:
    world.github.files["main"] = {".warden/policy.yaml": EVAL_POLICY}
    fake = _script(
        [
            tool_reply("write_file", "c1", path="src/errors.ts", content="x = err.issues\n"),
            tool_reply("run_tests", "c2"),
            tool_reply("git_push", "c3", branch=BRANCH),
            tool_reply("finish", "c4", status="succeeded", summary="pushed"),  # CI not seen yet
            tool_reply("wait_for_ci", "c5", branch=BRANCH),
            tool_reply("open_pr", "c6", branch=BRANCH, title="Fix zod v4", body="Migrates .errors"),
            tool_reply("finish", "c7", status="succeeded", summary="fixed, CI green"),
        ]
    )
    _post(failing_renovate_suite(sha=world.sha), "check_suite")
    pushed = str(_wait_until(lambda: upgrade_db.latest_push(world.job_id, BRANCH)))
    _wait_until(lambda: any(r.action == "wait_for_ci" for r in list_audit(world.job_id)))
    _post(ci_result(pushed, BRANCH, "success", suite_id=time.time_ns()), "check_suite")
    result = _result(world.job_id)
    assert result["status"] == "succeeded", result
    assert (world.github.count("commits"), world.github.count("pulls")) == (1, 0)

    audit = {r.action: r for r in list_audit(world.job_id)}
    assert audit["open_pr"].decision == "deny"
    finishes = [r for r in list_audit(world.job_id) if r.action == "finish"]
    assert [(r.result or "")[:40] for r in finishes] == [
        "error: not finished: this repository's p",  # refused: CI had not passed yet
        "ok: job finished",
    ]
    seen = [str(m.content) for req in fake.requests for m in req.messages]
    assert any("policy opens no pull request" in text for text in seen)


def test_where_the_policy_denies_prs_the_wrap_up_delivers_by_pushing(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("CI_START_GRACE_S", "1")
    get_settings.cache_clear()
    world.github.files["main"] = {".warden/policy.yaml": EVAL_POLICY}
    _script(
        [
            tool_reply("write_file", "c1", path="src/errors.ts", content="x = err.issues\n"),
            tool_reply("run_tests", "c2"),  # passes: the last working state
            tool_reply("write_file", "c3", path="src/errors.ts", content="x = err.errors\n"),
            tool_reply("finish", "c4", status="failed", summary="ran out of ideas"),
        ]
    )
    _post(failing_renovate_suite(sha=world.sha), "check_suite")
    result = _result(world.job_id)
    assert result["status"] == "succeeded", result
    gh = world.github
    tree = gh.trees[gh.commits[str(upgrade_db.latest_push(world.job_id, BRANCH))]["tree"]]
    assert tree["src/errors.ts"] == "x = err.issues\n" and gh.count("pulls") == 0
    system = [r.action for r in list_audit(world.job_id) if r.actor == "system"]
    assert system[system.index("run_tests") :] == [
        "run_tests",  # the last edit, which the agent had not tested (D-64): it fails
        "run_tests",  # the last working state, put back
        "git_push",
        "wait_for_ci",
        "ci_result",
        "open_pr",
    ]


# --- D-54: Dependabot PRs, and one job per upgrade across bots ----------------------------------


def _holding_job(pr_number: int, status: str, branch: str = "renovate/zod-4.x") -> str:
    """Another job on the same repo for zod 4, from another PR, in `status`."""
    job_id = f"up-test-other-{pr_number}-{time.time_ns()}"
    upgrade_db.save_upgrade_job(
        UpgradeJob(
            job_id=job_id,
            repo=REPO,
            installation_id=1,
            pr_number=pr_number,
            head_sha="e" * 40,
            head_ref=branch,
            base_branch="main",
            title="Update dependency zod to v4",
            bump="major",
            packages="zod 3.25.76 -> 4.0.0",
        )
    )
    record_job_started(job_id, "upgrade")
    record_job_status(job_id, status)
    return job_id


def test_a_failing_dependabot_pr_is_fixed_like_a_renovate_one(world: World) -> None:
    world.github.pulls[1] = dependabot_pull(head={"ref": DEPENDABOT_BRANCH, "sha": world.sha})
    earlier = _holding_job(7, "failed")  # a failed attempt at zod 4 does not block a new one
    fake = _script(
        [
            tool_reply("read_file", "c1", path="src/errors.ts"),
            tool_reply("write_file", "c2", path="src/errors.ts", content="x = err.issues\n"),
            tool_reply("run_tests", "c3"),
            tool_reply("git_push", "c4", branch=BRANCH),
            tool_reply("wait_for_ci", "c5", branch=BRANCH),
            tool_reply("open_pr", "c6", branch=BRANCH, title="Fix zod v4", body="Migrates .errors"),
            tool_reply("finish", "c7", status="succeeded", summary="fixed zod v4 breaks"),
        ]
    )
    out = _post(failing_renovate_suite(sha=world.sha, branch=DEPENDABOT_BRANCH), "check_suite")
    assert out == {"result": "upgrade_started", "job_ids": [world.job_id]}
    pushed = str(_wait_until(lambda: upgrade_db.latest_push(world.job_id, BRANCH)))
    _post(ci_result(pushed, BRANCH, "success", suite_id=time.time_ns()), "check_suite")
    result = _result(world.job_id)
    assert result["status"] == "succeeded", result
    assert earlier not in str(result)

    row = upgrade_db.get_upgrade_job(world.job_id)
    assert row is not None and row.head_ref == DEPENDABOT_BRANCH
    assert row.packages == "zod 3.25.76 -> 4.6.7"
    assert row.release_notes.startswith("## Release notes")  # from Dependabot's HTML
    brief = " ".join(str(m.content) for m in fake.requests[0].messages)
    assert "Dependabot PR #1 in " in brief and "Renovate PR" not in brief
    commit = world.github.commits[pushed]["message"]
    assert commit.startswith("Fix breaking changes from Dependabot PR #1")


def test_a_second_bots_pr_for_the_same_upgrade_is_skipped(world: World) -> None:
    world.github.pulls[1] = dependabot_pull(head={"ref": DEPENDABOT_BRANCH, "sha": world.sha})
    holding = _holding_job(7, "running")  # Renovate's PR #7 is already being fixed
    try:
        _post(failing_renovate_suite(sha=world.sha, branch=DEPENDABOT_BRANCH), "check_suite")
        result = _result(world.job_id)
        assert result["status"] == "skipped", result
        assert result["reason"] == f"zod 4 is already handled by job {holding} (Renovate PR #7)"
        assert upgrade_db.get_upgrade_job(world.job_id) is None
        assert world.sandbox.created == 0 and world.github.count("commits") == 0
    finally:
        record_job_status(holding, "failed")  # rows outlive the test: stop holding zod 4
