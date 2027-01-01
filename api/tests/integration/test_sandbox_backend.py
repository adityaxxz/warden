"""Sandbox-backed workspace tools (D-07) against an in-memory E2B fake and local Postgres.

The real E2B path is covered by tests/live/test_e2b_live.py (opt-in, spends credit).
"""

import re
import time
from collections.abc import Callable, Iterator
from datetime import timedelta
from typing import Any

import httpx
import pytest
from dbos import DBOS, SetWorkflowID

from tests.fake_sandbox import FakeProvider, FakeSandbox
from warden.agent.loop import AgentResult, AgentTask, agent_workflow
from warden.config import get_settings
from warden.db import sandbox as db
from warden.llm.budget import ProviderLimits, QuotaCalendar
from warden.llm.fake import FakeLLM, tool_reply
from warden.llm.ledger import InMemoryLedger
from warden.llm.router import LLMRouter
from warden.llm.runtime import set_router
from warden.llm.types import LLMResponse
from warden.observability.audit import list_audit
from warden.tools.base import ToolError, ToolResult, clear_backend, set_backend
from warden.tools.checks import CHECK_DIR, Baseline
from warden.tools.sandbox import REPO_DIR, RepoSpec, SandboxBackend, backend_from_last_session
from warden.tools.specs import parse_args

pytestmark = pytest.mark.integration

Make = Callable[..., tuple[SandboxBackend, FakeProvider]]
REPO = RepoSpec("https://github.com/adityaxxz/warden-demo-zod.git", "renovate/zod-4.x", "main")
FILES = {
    "package.json": '{"name": "demo"}',
    "package-lock.json": '{"lockfileVersion": 3}',
    "src/errors.ts": "for (const issue of err.errors) {}\n",
    "src/import.ts": "summary.problems += result.error.errors.length;\n",
}
EXPECT = {"src/errors.ts": "err.issues", "src/import.ts": "error.issues"}


def _no_policy() -> httpx.Client:
    return httpx.Client(transport=httpx.MockTransport(lambda _r: httpx.Response(404)))


@pytest.fixture
def make() -> Iterator[Make]:
    def build(**provider_kwargs: object) -> tuple[SandboxBackend, FakeProvider]:
        provider = FakeProvider(dict(FILES), dict(EXPECT), **provider_kwargs)  # type: ignore[arg-type]
        job_id = f"sbx-test-{time.time_ns()}"
        return SandboxBackend(job_id, REPO, provider, http=_no_policy()), provider

    yield build


def call(backend: SandboxBackend, tool: str, **args: object) -> ToolResult:
    return backend.execute(tool, parse_args(tool, args), None)


def test_tools_share_one_sandbox_and_install_once(make: Make) -> None:
    backend, provider = make()
    assert call(backend, "read_file", path="src/errors.ts").output == FILES["src/errors.ts"]
    first = call(backend, "run_tests")
    assert first.ok and first.output.startswith("FAILED (exit code 1)")
    assert first.output.rstrip().endswith("FAIL src/errors.ts, src/import.ts")  # tail kept
    assert "earlier characters cut" in first.output

    call(backend, "write_file", path="src/errors.ts", content="for (const i of err.issues) {}\n")
    call(backend, "write_file", path="./src/import.ts", content="p += r.error.issues.length;\n")
    hits = call(backend, "search_code", query="issues").output
    assert hits.splitlines() == [
        "src/errors.ts:1:for (const i of err.issues) {}",
        "src/import.ts:1:p += r.error.issues.length;",
    ]
    assert call(backend, "search_code", query="no-such-text").output == "no matches"
    assert call(backend, "run_tests").output.startswith("PASSED")

    assert provider.created == 1 and provider.installs == 1
    assert provider.create_metadata == [{"job_id": backend.job_id}]
    assert backend.changed_files() == ["src/errors.ts", "src/import.ts"]
    assert set(provider.only().keep_alive_calls) == {get_settings().sandbox_idle_timeout_s}
    session = db.active_session(backend.job_id)
    assert session is not None and session.ref == REPO.ref and session.vcpu == 2


@pytest.mark.parametrize("path", ["../etc/passwd", "/etc/passwd", "src/../../x", "C:/x", ""])
def test_paths_outside_the_repo_are_rejected_before_any_sandbox(make: Make, path: str) -> None:
    backend, provider = make()
    r = call(backend, "read_file", path=path)
    assert not r.ok and "invalid path" in r.output
    assert not call(backend, "write_file", path=path, content="x").ok
    assert provider.created == 0


def test_missing_file_is_a_tool_error(make: Make) -> None:
    backend, _ = make()
    r = call(backend, "read_file", path="src/nope.ts")
    assert not r.ok and r.output == "no such file: src/nope.ts"


def test_expired_sandbox_is_recreated_with_edits_replayed(make: Make) -> None:
    backend, provider = make()
    edited = "for (const i of err.issues) {}\n"
    call(backend, "write_file", path="src/errors.ts", content=edited)
    first = provider.only()
    first.kill()  # idle timeout, the one-hour cap, or E2B losing it: all look like this

    assert call(backend, "read_file", path="src/errors.ts").output == edited
    assert provider.created == 2 and provider.node_setups == 2  # Node set up per sandbox
    second = provider.only()
    assert second.files[f"{REPO_DIR}/src/errors.ts"] == edited  # replayed from workspace_files
    assert any(c.startswith("git init") for c in second.commands)

    usage = db.sandbox_usage(get_settings(), backend.job_id)
    assert usage.sessions == 2
    old = db.latest_session(backend.job_id)
    assert old is not None and old.sandbox_id == second.sandbox_id


def test_expired_session_is_billed_until_its_idle_timeout(make: Make) -> None:
    backend, provider = make()
    call(backend, "read_file", path="package.json")
    session = db.active_session(backend.job_id)
    assert session is not None
    provider.only().kill()
    call(backend, "read_file", path="package.json")
    s = get_settings()
    with db.new_session() as dbs:
        ended = dbs.get(db.SandboxSession, session.id)
    assert ended is not None and ended.end_reason == "expired" and ended.ended_at is not None
    assert ended.ended_at <= ended.last_used_at + timedelta(seconds=s.sandbox_idle_timeout_s)


def test_a_new_process_reconnects_instead_of_creating(make: Make) -> None:
    backend, provider = make()
    call(backend, "write_file", path="src/errors.ts", content="x = err.issues\n")
    recovered = backend_from_last_session(backend.job_id, provider)
    assert recovered is not None and recovered.repo == REPO
    assert call(recovered, "read_file", path="src/errors.ts").output == "x = err.issues\n"
    assert provider.created == 1


def test_close_kills_the_sandbox_and_prices_the_session(make: Make) -> None:
    backend, provider = make()
    call(backend, "read_file", path="package.json")
    sandbox = provider.only()
    backend.close()
    backend.close()  # idempotent
    assert not sandbox.alive
    assert db.active_session(backend.job_id) is None
    last = db.latest_session(backend.job_id)
    assert last is not None and last.end_reason == "finished"
    usage = db.sandbox_usage(get_settings(), backend.job_id)
    assert usage.sessions == 1 and usage.cost_usd >= 0


def test_clone_failure_is_reported_and_the_session_closed(make: Make) -> None:
    backend, provider = make(clone_fails=True)
    r = call(backend, "read_file", path="package.json")
    assert not r.ok and "could not clone" in r.output
    last = db.latest_session(backend.job_id)
    assert last is not None and last.end_reason == "failed"
    assert not any(s.alive for s in provider.sandboxes.values())


def test_node_setup_failure_is_reported_and_the_session_closed(make: Make) -> None:
    backend, provider = make(node_fails=True)
    r = call(backend, "run_tests")
    assert not r.ok and "could not set up Node.js" in r.output
    assert provider.node_setups == 1
    last = db.latest_session(backend.job_id)
    assert last is not None and last.end_reason == "failed"


def test_side_effecting_tools_never_run_in_the_sandbox(make: Make) -> None:
    backend, provider = make()
    r = call(backend, "git_push", branch="warden/zod-4")
    assert not r.ok and "not available in the sandbox" in r.output
    assert provider.created == 0


def test_policy_comes_from_github_not_the_sandbox() -> None:
    seen: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(str(request.url))
        return httpx.Response(200, text="deny: []\n")

    http = httpx.Client(transport=httpx.MockTransport(handler))
    provider = FakeProvider(dict(FILES))
    backend = SandboxBackend("sbx-policy", REPO, provider, http=http)
    assert backend.policy_text() == "deny: []\n"
    assert seen == [
        "https://raw.githubusercontent.com/adityaxxz/warden-demo-zod/main/.warden/policy.yaml"
    ]
    assert provider.created == 0
    no_policy = SandboxBackend("sbx-policy", REPO, provider, http=_no_policy())
    assert no_policy.policy_text() is None


# --- through the agent loop ------------------------------------------------------------------


@pytest.fixture
def scripted(dbos_runtime: None) -> Iterator[Callable[[list[LLMResponse]], None]]:
    def install(script: list[LLMResponse]) -> None:
        limits = {
            "fake": ProviderLimits(
                provider="fake",
                rpm=1000,
                rpd=1000,
                pool_daily_requests={"user_jobs": 1000, "eval_dev": 1000},
            )
        }
        fake = FakeLLM(script, name="fake")
        set_router(LLMRouter({"fake": fake}, InMemoryLedger(limits, QuotaCalendar())))

    yield install
    set_router(None)


def test_agent_job_fixes_code_in_the_sandbox_and_releases_it(
    scripted: Callable[[list[LLMResponse]], None],
) -> None:
    scripted(
        [
            tool_reply("read_file", "c1", path="src/errors.ts"),
            tool_reply("write_file", "c2", path="src/errors.ts", content="x = err.issues\n"),
            tool_reply("write_file", "c3", path="src/import.ts", content="y = error.issues\n"),
            tool_reply("run_tests", "c4"),
            tool_reply("finish", "c5", status="succeeded", summary="migrated .errors"),
        ]
    )
    provider = FakeProvider(dict(FILES), dict(EXPECT))
    job_id = f"sbx-agent-{time.time_ns()}"
    set_backend(job_id, SandboxBackend(job_id, REPO, provider, http=_no_policy()))
    task = AgentTask.model_validate(
        {"goal": "Upgrade zod.", "rules": [], "llm_policy": "pinned_model", "pinned": "fake"}
    )
    try:
        with SetWorkflowID(job_id):
            handle = DBOS.start_workflow(agent_workflow, task.model_dump(mode="json"))
        result = AgentResult.model_validate(handle.get_result())
    finally:
        clear_backend(job_id)

    assert result.status == "succeeded", result
    audit = list_audit(job_id)
    run_tests = next(r for r in audit if r.action == "run_tests")
    assert run_tests.result is not None and run_tests.result.startswith("ok: PASSED")
    # finish_job_step released the sandbox
    assert not any(s.alive for s in provider.sandboxes.values())
    last = db.latest_session(job_id)
    assert last is not None and last.end_reason == "finished"


# --- D-27: replace_in_file and codemods -------------------------------------------------------


def test_replace_in_file_needs_one_exact_match_and_is_recorded(make: Make) -> None:
    backend, _ = make()
    missing = call(backend, "replace_in_file", path="src/errors.ts", old_text="nope", new_text="x")
    assert not missing.ok and "not found" in missing.output
    backend.execute(
        "write_file", parse_args("write_file", {"path": "src/twice.ts", "content": "a a"}), None
    )
    twice = call(backend, "replace_in_file", path="src/twice.ts", old_text="a", new_text="b")
    assert not twice.ok and "appears 2 times" in twice.output
    ok = call(
        backend,
        "replace_in_file",
        path="src/errors.ts",
        old_text="err.errors",
        new_text="err.issues",
    )
    assert ok.ok, ok.output
    assert (
        call(backend, "read_file", path="src/errors.ts").output
        == "for (const issue of err.issues) {}\n"
    )
    assert db.workspace_files(backend.job_id)["src/errors.ts"].startswith(
        "for (const issue of err.issues)"
    )


def test_codemod_keeps_src_changes_and_reverts_the_rest(make: Make) -> None:
    backend, provider = make()
    provider.codemod_edits = {
        "src/errors.ts": "for (const issue of err.issues) {}\n",  # kept
        "src/new.ts": "export {};\n",  # new under src/: kept
        "package.json": '{"name": "changed"}',  # outside src/: put back
        "test/cheat.test.ts": "it.skip()",  # new outside src/: removed
    }
    run = backend.run_codemod(("npx", "--yes", "zod-v3-to-v4@1.22.5", "tsconfig.json", "-y"))
    assert run.exit_code == 0
    assert sorted(run.files) == ["src/errors.ts", "src/new.ts"]
    assert sorted(run.reverted) == ["package.json", "test/cheat.test.ts"]
    assert provider.codemods == ["npx --yes zod-v3-to-v4@1.22.5 tsconfig.json -y"]
    sbx = provider.only()
    assert sbx.files[f"{REPO_DIR}/package.json"] == FILES["package.json"]
    assert f"{REPO_DIR}/test/cheat.test.ts" not in sbx.files
    assert sorted(db.workspace_files(backend.job_id)) == ["src/errors.ts", "src/new.ts"]
    assert provider.installs == 1  # dependencies installed first, once


def test_a_long_wait_is_not_billed_as_sandbox_time(make: Make) -> None:
    """Run 8: the job waited 9 hours for approval after its last sandbox call. E2B stopped the
    sandbox after the idle timeout; the ledger must not book the 9 hours."""
    backend, _ = make()
    call(backend, "read_file", path="package.json")
    session = db.active_session(backend.job_id)
    assert session is not None
    long_ago = session.last_used_at - timedelta(hours=9)
    with db.new_session() as dbs:
        row = dbs.get(db.SandboxSession, session.id)
        assert row is not None
        row.created_at, row.last_used_at = long_ago - timedelta(minutes=2), long_ago
        dbs.commit()
    s = get_settings()
    cap = 120 + s.sandbox_idle_timeout_s
    open_usage = db.sandbox_usage(s, backend.job_id)  # while the job is still waiting
    assert open_usage.seconds <= cap
    backend.close()  # the cached handle's kill succeeds quietly, as with a gone E2B sandbox
    closed = db.sandbox_usage(s, backend.job_id)
    assert closed.seconds <= cap and closed.cost_usd < 0.05


def test_run_tests_compiles_first_so_a_build_only_break_is_not_called_working(make: Make) -> None:
    # D-47 amendment, the @apollo/server 5 case: the tests pass on code that no longer compiles,
    # and only the project's typecheck/build script catches it.
    line = "src/errors.ts(1,24): error TS2339: Property 'errors' does not exist on type 'ZodError'."
    backend, provider = make(build_errors={"src/errors.ts": line})
    call(backend, "write_file", path="src/import.ts", content="p += r.error.issues.length;\n")
    broken = call(backend, "run_tests").output
    assert broken.startswith("FAILED: the project does not compile")
    assert "the tests were not run" in broken
    assert "src/errors.ts" in broken and "TS2339 Property 'errors' does not exist" in broken
    call(backend, "write_file", path="src/errors.ts", content="for (const i of err.issues) {}\n")
    assert call(backend, "run_tests").output.startswith("PASSED")
    assert provider.checks == 2  # the check runs on every run_tests, before npm test


def test_a_new_dependency_in_package_json_is_installed_and_its_lockfile_pushed(make: Make) -> None:
    # D-48: the agent adds a package (Apollo 5's Express integration moved to its own package);
    # `npm ci` would refuse the stale lockfile, so Warden runs npm install, which updates it.
    backend, provider = make()
    pkg = '{"name": "demo", "dependencies": {"@as-integrations/express5": "^1.1.2"}}'
    call(backend, "write_file", path="package.json", content=pkg)
    call(backend, "write_file", path="src/errors.ts", content="for (const i of err.issues) {}\n")
    call(backend, "write_file", path="src/import.ts", content="p += r.error.issues.length;\n")
    out = call(backend, "run_tests").output
    assert out.startswith("PASSED")  # the note is appended, so callers still see PASSED first
    assert "updated package-lock.json; it is pushed with your fix" in out
    assert provider.lock_updates == 1
    assert "package-lock.json" in backend.changed_files()  # pushed with the fix, for review
    again = call(backend, "run_tests").output
    assert provider.lock_updates == 1 and "updated package-lock.json" not in again


def test_an_edit_that_loosens_tsconfig_is_refused_and_the_plain_arm_is_not_checked() -> None:
    files = dict(FILES) | {"tsconfig.json": '{"compilerOptions": {"strict": true}}'}
    loose = '{"compilerOptions": {"strict": true, "noImplicitAny": false}}'
    checked = SandboxBackend(
        f"sbx-test-{time.time_ns()}",
        REPO,
        FakeProvider(dict(files), dict(EXPECT)),
        http=_no_policy(),
    )
    out = call(checked, "write_file", path="tsconfig.json", content=loose)
    assert not out.ok
    assert out.output.startswith("edit to tsconfig.json rejected: it sets noImplicitAny off")
    out = call(
        checked,
        "replace_in_file",
        path="tsconfig.json",
        old_text='"strict": true',
        new_text='"strict": false',
    )
    assert not out.ok and "strict off" in out.output
    assert call(checked, "read_file", path="tsconfig.json").output == files["tsconfig.json"]
    assert checked.changed_files() == []
    plain = SandboxBackend(
        f"sbx-test-{time.time_ns()}",
        REPO,
        FakeProvider(dict(files), dict(EXPECT)),
        http=_no_policy(),
        edit_checks=False,
    )
    assert call(plain, "write_file", path="tsconfig.json", content=loose).ok  # D-46: no edit checks


def test_the_read_tool_shows_parts_but_edits_still_see_the_whole_file(make: Make) -> None:
    backend, provider = make()
    long = "\n".join(f"const value{n} = {n};" for n in range(1, 881))
    provider.repo_files["src/long.ts"] = long
    first = call(backend, "read_file", path="src/long.ts").output
    assert first.startswith("[src/long.ts: lines 1-") and "of 880; read on with" in first
    assert len(first) <= get_settings().agent_tool_output_chars  # never cut a second time
    part = call(backend, "read_file", path="src/long.ts", start_line=870, end_line=871).output
    assert part.endswith("const value870 = 870;\nconst value871 = 871;")
    edit = call(
        backend, "replace_in_file", path="src/long.ts", old_text="value871 = 871", new_text="v = 1"
    )
    assert edit.ok
    saved = db.workspace_files(backend.job_id)["src/long.ts"]
    assert saved == long.replace("value871 = 871", "v = 1")  # nothing lost around the edit
    assert not call(backend, "read_file", path="src/long.ts", start_line=881).ok


def test_a_recreated_sandbox_installs_before_it_says_a_package_file_is_missing(make: Make) -> None:
    """D-60: after hours of waiting for a person the sandbox was new, and reading any file of an
    installed package failed until the next run_tests."""
    backend, provider = make()
    assert not call(backend, "read_file", path="node_modules/zod/index.d.ts").ok
    assert provider.installs == 1  # it looked properly, once
    assert not call(backend, "read_file", path="node_modules/zod/index.d.ts").ok
    assert not call(backend, "read_file", path="src/nope.ts").ok
    assert provider.installs == 1


def test_the_usage_script_runs_with_the_upgraded_packages(make: Make) -> None:
    backend, provider = make(usage={"analysed": True, "configs": ["package.json"]})
    facts = backend.usage(["zod", "@scope/x"])
    assert facts.analysed and facts.sites == [] and facts.configs == ["package.json"]
    assert provider.usage_requests == [["zod", "@scope/x"]]
    provider.usage = None
    with pytest.raises(ToolError, match="usage analysis failed"):
        backend.usage(["zod"])


def test_a_failing_compile_gets_member_hints_on_the_warden_arm_only() -> None:
    # D-53: the compiler truncates long types with ...; Warden appends the names the type has
    line = "src/errors.ts(1,24): error TS2339: Property 'errors' does not exist on type 'ZodError'."
    hint: dict[str, object] = {
        "file": "src/errors.ts",
        "line": 1,
        "code": "TS2339",
        "missing": "errors",
        "kind": "member",
        "closest": ["issues"],
        "names": ["issues", "format", "flatten"],
        "total": 3,
    }

    def backend(packages: tuple[str, ...]) -> tuple[SandboxBackend, FakeProvider]:
        provider = FakeProvider(
            dict(FILES), dict(EXPECT), build_errors={"src/errors.ts": line}, member_hints=[hint]
        )
        job_id = f"sbx-test-{time.time_ns()}"
        return SandboxBackend(
            job_id, REPO, provider, http=_no_policy(), hint_packages=packages
        ), provider

    warden, provider = backend(("zod",))
    # every failing compile gets them, not just the first: E2B refuses to overwrite a file in
    # /tmp (the fake too), and the live jira jobs of 2026-12-17 lost every hint after the first
    for _ in range(2):
        out = call(warden, "run_tests").output
        assert out.startswith("FAILED: the project does not compile")
        assert "Warden: names the new types really have" in out
        assert "src/errors.ts:1 'errors': closest names on that type: issues" in out
    assert provider.member_runs == 2
    plain, plain_provider = backend(())  # D-46: the plain arm gets no hints
    assert "names the new types" not in call(plain, "run_tests").output
    assert plain_provider.member_runs == 0


def test_member_hints_only_run_for_errors_they_can_explain() -> None:
    line = "src/errors.ts(1,1): error TS2345: Argument of type 'A' is not assignable to 'B'."
    provider = FakeProvider(dict(FILES), dict(EXPECT), build_errors={"src/errors.ts": line})
    job_id = f"sbx-test-{time.time_ns()}"
    warden = SandboxBackend(job_id, REPO, provider, http=_no_policy(), hint_packages=("zod",))
    assert call(warden, "run_tests").output.startswith("FAILED: the project does not compile")
    assert provider.member_runs == 0


def test_a_compile_failure_inside_npm_ci_is_reported_as_a_compile_failure(make: Make) -> None:
    # Held-out martian (2026-12-18): npm ci runs the project's own `prepare` build, and tsc prints
    # its pretty form; every run_tests said "installing dependencies failed", so the errors were
    # buried and the step budget never saw progress.
    line = "src/errors.ts:1:24 - error TS2339: Property 'errors' does not exist on type 'ZodError'."
    backend, provider = make(
        prepare_errors={"src/errors.ts": line}, ts_errors={"src/errors.ts": line}
    )
    first = call(backend, "run_tests").output
    assert first.startswith("FAILED: the project does not compile (npm ci runs its build")
    assert "TypeScript errors: 1 in 1 files" in first and "line 1: TS2339" in first
    assert provider.install_marks == 1
    # the install counts as done: the next run reaches the tests, which compile first
    second = call(backend, "run_tests").output
    assert "installing dependencies" not in second and "TypeScript errors: 1 in 1 files" in second
    call(backend, "write_file", path="src/errors.ts", content="for (const i of err.issues) {}")
    call(backend, "write_file", path="src/import.ts", content="p += r.error.issues.length;")
    assert call(backend, "run_tests").output.startswith("PASSED")


def test_an_install_that_really_fails_is_still_an_install_failure(make: Make) -> None:
    # a dependency's own build error is not the project's compile
    line = "node_modules/dep/index.ts:1:1 - error TS1005: ';' expected."
    backend, provider = make(prepare_errors={"src/errors.ts": line})
    assert call(backend, "run_tests").output.startswith("FAILED: installing dependencies failed")
    assert provider.install_marks == 0


def test_the_agents_changes_are_formatted_by_the_projects_tools_on_the_warden_arm_only() -> None:
    # D-56, held-out martian run 1 (2026-12-18): it compiled and passed 32 of 32 tests, and was
    # lost on one Prettier line-wrap in the project's lint that the model could not reflow.
    written = "for (const issue of err.issues) {}"
    tidy = "for (const issue of err.issues) {}\n"

    def backend(on: bool) -> tuple[SandboxBackend, FakeProvider]:
        provider = FakeProvider(dict(FILES), dict(EXPECT), formatted={"src/errors.ts": tidy})
        job_id = f"sbx-test-{time.time_ns()}"
        backend = SandboxBackend(job_id, REPO, provider, http=_no_policy(), format_changes=on)
        return backend, provider

    warden, provider = backend(True)
    call(warden, "write_file", path="src/errors.ts", content=written)
    call(warden, "write_file", path="src/import.ts", content="p += r.error.issues.length;")
    out = call(warden, "run_tests").output
    assert out.startswith("PASSED")  # the note is appended, never prepended
    assert "Warden formatted 1 file(s) you changed with the project's Prettier and ESLint" in out
    assert "src/errors.ts. Read a file again" in out
    assert provider.format_runs == [["src/errors.ts", "src/import.ts"]]
    # recorded like an agent write: git_push sends the formatted file, a new sandbox replays it
    assert db.workspace_files(warden.job_id)["src/errors.ts"] == tidy
    assert "Warden formatted" not in call(warden, "run_tests").output  # nothing left to change

    plain, plain_provider = backend(False)  # D-46: the plain arm is not formatted
    call(plain, "write_file", path="src/errors.ts", content=written)
    assert "Warden formatted" not in call(plain, "run_tests").output
    assert plain_provider.format_runs == []
    assert db.workspace_files(plain.job_id)["src/errors.ts"] == written


def test_a_project_without_a_configured_formatter_is_left_as_it_is() -> None:
    provider = FakeProvider(
        dict(FILES), dict(EXPECT), formatted={"src/errors.ts": "changed\n"}, format_tools=""
    )
    job_id = f"sbx-test-{time.time_ns()}"
    warden = SandboxBackend(job_id, REPO, provider, http=_no_policy(), format_changes=True)
    call(warden, "write_file", path="src/errors.ts", content="for (const i of err.issues) {}")
    assert "Warden formatted" not in call(warden, "run_tests").output
    assert db.workspace_files(job_id)["src/errors.ts"] == "for (const i of err.issues) {}"


# --- D-62: lookups that show enough and say what they searched ------------------------------------

TYPES = """export type IdRequest = string;
export type BlockRequest = {
    embed: {
        url: string;
    };
    type?: "embed";
} | {
    table: {
        width: number;
    };
    type?: "table";
};
export interface Other {
    id: IdRequest;
}
export declare class Client {
    call(args: {
        id: string;
    }): void;
    close(): void;
}
"""


def _typed(make: Make, packages: tuple[str, ...]) -> SandboxBackend:
    _, provider = make()
    provider.repo_files["node_modules/notion/index.d.ts"] = TYPES
    job_id = f"sbx-types-{time.time_ns()}"
    return SandboxBackend(job_id, REPO, provider, http=_no_policy(), hint_packages=packages)


def test_api_lookup_shows_a_declaration_in_full(make: Make) -> None:
    backend = _typed(make, ("notion",))
    found = backend.api_lookup("BlockRequest", ["notion"])
    assert "In full (node_modules/notion/index.d.ts, lines 2-12):" in found
    assert 'type?: "table";\n};' in found and "interface Other" not in found.split("In full")[1]
    interface = backend.api_lookup("Other", ["notion"]).split("In full")[1]
    assert "lines 13-15" in interface and "class Client" not in interface
    whole_class = backend.api_lookup("Client", ["notion"]).split("In full")[1]
    assert "lines 16-21" in whole_class and "close(): void;" in whole_class
    one_line = backend.api_lookup("IdRequest", ["notion"])
    assert "In full" not in one_line  # the matched line already says it all


def test_a_long_declaration_says_where_to_read_on(make: Make) -> None:
    _, provider = make()
    body = "".join(f"    field{n}: string;\n" for n in range(400))
    provider.repo_files["node_modules/notion/index.d.ts"] = f"export type Big = {{\n{body}}};\n"
    job_id = f"sbx-types-{time.time_ns()}"
    backend = SandboxBackend(job_id, REPO, provider, http=_no_policy())
    found = backend.api_lookup("Big", ["notion"])
    assert "lines 1-402" in found and len(found) < 4_000
    (at,) = re.findall(r"read_file node_modules/notion/index.d.ts from start_line (\d+)", found)
    assert f"field{int(at) - 3}: string" in found and f"field{int(at) - 2}: string" not in found


def test_a_search_with_no_match_looks_in_the_upgraded_types(make: Make) -> None:
    backend = _typed(make, ("notion",))
    hit = call(backend, "search_code", query='type?: "table"').output
    assert hit.startswith("no matches in this repository's own files.")
    assert 'node_modules/notion/index.d.ts:11:    type?: "table";' in hit
    miss = call(backend, "search_code", query="nowhere-at-all").output
    assert "or in the type definitions of notion" in miss and "are not searched" in miss
    # a match in the project itself is all the agent needs
    assert "node_modules" not in call(backend, "search_code", query="err.errors").output


# --- D-64 ----------------------------------------------------------------------------------------


def test_an_edit_may_not_undo_the_upgrade(make: Make) -> None:
    _, provider = make()
    now = '{"name": "demo", "dependencies": {"zod": "^4.0.0", "ms": "^2.0.0"}}'
    provider.repo_files["package.json"] = now
    job_id = f"sbx-kept-{time.time_ns()}"
    backend = SandboxBackend(job_id, REPO, provider, http=_no_policy(), keep={"zod": "4.6.7"})
    back = call(
        backend, "replace_in_file", path="package.json", old_text='"^4.0.0"', new_text='"3.25.0"'
    )
    assert not back.ok and "edit to package.json rejected: it undoes the upgrade" in back.output
    whole = call(backend, "write_file", path="package.json", content=now.replace("^4.0.0", "^3"))
    assert not whole.ok and backend.changed_files() == []
    # any other change to the file is the job's to make
    assert call(
        backend, "replace_in_file", path="package.json", old_text='"^2.0.0"', new_text='"^2.1.0"'
    ).ok


def test_writing_nothing_removes_only_what_the_job_created(make: Make) -> None:
    backend, provider = make()
    call(backend, "write_file", path="jest.config.mjs", content="export default {};\n")
    out = call(backend, "write_file", path="jest.config.mjs", content="")
    assert out.ok and out.output == "removed jest.config.mjs (this job had created it)"
    assert backend.changed_files() == []
    assert not call(backend, "read_file", path="jest.config.mjs").ok
    assert not any(f.endswith("jest.config.mjs") for f in provider.only().files)

    text = "module.exports = {};"
    call(backend, "write_file", path="jest.config.ts", content=text)
    call(backend, "replace_in_file", path="jest.config.ts", old_text=text, new_text="")
    assert backend.changed_files() == []

    # a file of the repository is emptied, not deleted; a new empty file stays
    call(backend, "write_file", path="src/errors.ts", content="")
    call(backend, "write_file", path=".gitkeep", content="")
    assert backend.changed_files() == [".gitkeep", "src/errors.ts"]
    assert call(backend, "read_file", path="src/errors.ts").output == ""


def test_lookups_work_while_the_projects_own_build_fails(make: Make) -> None:
    broken = {"src/errors.ts": "src/errors.ts(1,5): error TS2339: Property 'errors' is gone."}
    _, provider = make(prepare_errors=broken)
    provider.repo_files["node_modules/notion/index.d.ts"] = TYPES
    backend = SandboxBackend(f"sbx-ready-{time.time_ns()}", REPO, provider, http=_no_policy())
    # the first call of a new sandbox, as after a long wait for a review or a person
    found = backend.api_lookup("BlockRequest", ["notion"])
    assert "did not install" not in found and "export type BlockRequest" in found
    assert provider.install_marks == 1


# --- D-65: Jest and packages that are ES modules only --------------------------------------------


ESM_FILES = {"package.json": '{"name": "demo", "jest": {"resolver": "r"}}'}


def _jest(make: Make, packages: tuple[str, ...] = ("acme",), **kw: object) -> Any:
    _, provider = make(**kw)
    provider.expectations.clear()  # every test passes once the packages load
    job_id = f"sbx-esm-{time.time_ns()}"
    backend = SandboxBackend(job_id, REPO, provider, http=_no_policy(), hint_packages=packages)
    return backend, provider


def test_jest_is_set_up_for_the_whole_chain_and_the_tests_run_again(make: Make) -> None:
    setup = {"packages": ["acme", "acme-io"], "engines": ">=18", "files": ESM_FILES}
    backend, provider = _jest(make, esm_setup=setup)
    out = call(backend, "run_tests").output
    assert out.startswith("PASSED") and "Warden set Jest up for them" in out
    assert provider.esm_requests == [
        {
            "packages": ["acme"],
            "resolver": "jest-esm-resolver.cjs",
            "transform": "jest-esm-transform.cjs",
        }
    ]
    # recorded like the agent's own files, so they are pushed and replayed
    assert backend.changed_files() == [
        "jest-esm-resolver.cjs",
        "jest-esm-transform.cjs",
        "package.json",
    ]
    assert "Warden set Jest up" not in call(backend, "run_tests").output  # once
    assert len(provider.esm_requests) == 1


def test_a_setup_that_does_not_help_is_undone(make: Make) -> None:
    setup = {"packages": ["acme"], "files": ESM_FILES}
    backend, provider = _jest(make, esm_setup=setup, esm_fixed=False)
    out = call(backend, "run_tests").output
    assert out.startswith("FAILED (exit code 1)") and "Warden" not in out
    assert backend.changed_files() == []
    files = provider.only().files
    assert not any("jest-esm" in f for f in files)
    assert files["/home/user/repo/package.json"] == FILES["package.json"]
    assert provider.test_runs == 2
    call(backend, "run_tests")
    assert provider.test_runs == 3 and len(provider.esm_requests) == 1  # not tried again


def test_a_configuration_warden_cannot_edit_is_explained_once(make: Make) -> None:
    setup = {"packages": ["acme"], "reason": "it is a function", "lines": ["resolver: 'r'"]}
    backend, _ = _jest(make, esm_setup=setup)
    out = call(backend, "run_tests").output
    assert "Warden did not change the configuration itself (it is a function)" in out
    assert "defaultResolver" in out and "transpileModule" in out and "resolver: 'r'" in out
    assert len(out) < 4_000 and backend.changed_files() == []
    assert "defaultResolver" not in call(backend, "run_tests").output


def test_other_missing_modules_and_the_plain_arm_are_left_alone(make: Make) -> None:
    # the error names a package that is not one of the ES modules in the chain
    backend, _ = _jest(make, esm_setup={"packages": [], "files": ESM_FILES})
    assert "Warden" not in call(backend, "run_tests").output and backend.changed_files() == []
    backend, provider = _jest(make, (), esm_setup={"packages": ["acme"], "files": ESM_FILES})
    assert call(backend, "run_tests").output.startswith("FAILED")
    assert provider.esm_requests == []


# --- D-66: commands and the done check ----------------------------------------------------------


def _job(**provider: object) -> tuple[SandboxBackend, FakeProvider, Baseline]:
    files = FILES | {"package.json": '{"scripts": {"lint": "eslint ."}}'}
    fake = FakeProvider(files, dict(EXPECT), **provider)  # type: ignore[arg-type]
    base = Baseline(passed=["lint", "build"], scripts={"lint": "eslint ."})
    backend = SandboxBackend(
        f"sbx-test-{time.time_ns()}",
        REPO,
        fake,
        http=_no_policy(),
        commands=True,
        done_check=lambda: base,
    )
    return backend, fake, base


def test_a_command_is_for_looking_only() -> None:
    backend, fake, _ = _job()
    call(backend, "write_file", path="src/errors.ts", content="mine\n")

    def meddle(sbx: FakeSandbox, _command: str) -> None:
        sbx.files[f"{REPO_DIR}/src/errors.ts"] = "sed was here\n"
        sbx.files[f"{REPO_DIR}/test/a.test.ts"] = "it.skip()\n"

    fake.on_command, fake.command_result = meddle, (3, "some output")
    out = call(backend, "run_command", command="sed -i s/a/b/ src/errors.ts")
    assert out.ok and out.output.splitlines()[1:3] == ["exit code 3", "some output"]
    assert "Put back after the command: src/errors.ts, test/a.test.ts" in out.output
    assert call(backend, "read_file", path="src/errors.ts").output == "mine\n"
    assert not call(backend, "read_file", path="test/a.test.ts").ok
    assert backend.changed_files() == ["src/errors.ts"]
    assert not call(backend, "run_command", command="  ").ok


def test_a_command_that_breaks_the_sandbox_gets_a_new_one_with_the_saved_files() -> None:
    backend, fake, _ = _job()
    call(backend, "write_file", path="src/errors.ts", content="mine\n")
    fake.restore_fails = True
    out = call(backend, "run_command", command="rm -rf .git")
    assert not out.ok and "Do it another way" in out.output
    fake.restore_fails = False
    assert call(backend, "read_file", path="src/errors.ts").output == "mine\n"
    assert fake.created == 3 and sum(s.alive for s in fake.sandboxes.values()) == 1


def test_commands_are_for_wardens_upgrade_jobs_only(make: Make) -> None:
    backend, _ = make()
    out = call(backend, "run_command", command="ls")
    assert not out.ok and "not available" in out.output


def test_the_done_check_uses_only_the_files_to_be_pushed() -> None:
    backend, fake, base = _job()
    call(backend, "write_file", path="src/errors.ts", content="err.issues\n")
    # a leftover in the working folder must not help
    fake.only().files[f"{REPO_DIR}/src/import.ts"] = "error.issues\n"
    failed = backend.final_check(base).failed
    assert "`npm test` fails" in failed and "src/import.ts" in failed
    call(backend, "write_file", path="src/import.ts", content="error.issues\n")
    done = backend.final_check(base)
    assert done.failed == "" and fake.clean_installs == 2
    assert [n for n, where in fake.script_runs if where == CHECK_DIR][-2:] == ["lint", "build"]
    assert not any(p.startswith(CHECK_DIR) for p in fake.only().files)  # cleaned up
    assert backend.final_check(base) is done  # the same files are not checked twice


def test_a_lockfile_that_does_not_match_or_a_removed_check_stops_the_push() -> None:
    backend, _, base = _job(clean_install_error="npm ci can only install when in sync")
    call(backend, "write_file", path="src/errors.ts", content="err.issues\n")
    assert "Call run_tests: it updates the lockfile" in backend.final_check(base).failed
    call(backend, "write_file", path="package.json", content='{"scripts": {"lint": "exit 0"}}')
    assert "no longer runs what it did" in backend.final_check(base).failed
