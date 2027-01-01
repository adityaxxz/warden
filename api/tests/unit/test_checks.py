"""D-66: which checks count, what the agent and the reviewer are told, and the command report. The
two git scripts behind run_command run for real where there is a POSIX shell (CI)."""

import os
import subprocess
from pathlib import Path

import pytest

from warden.agent.loop import _for_audit, run_progress  # pyright: ignore[reportPrivateUsage]
from warden.agent.revisits import result_text
from warden.integrations.e2b_sandbox import CommandOutput
from warden.llm.types import ToolCall
from warden.tools import checks, shell
from warden.tools.checks import Baseline, Start
from warden.tools.sandbox import RepoSpec, clone_command
from warden.tools.shell import Bounded, Undone
from warden.tools.specs import tool_specs
from warden.upgrade import esm
from warden.upgrade.pr_body import PrFacts, render_pr_body


def test_the_agent_is_offered_commands_only_when_the_job_allows_them() -> None:
    assert "run_command" not in {t.name for t in tool_specs()}
    assert "run_command" in {t.name for t in tool_specs(commands=True)}


def test_a_check_may_change_but_not_disappear() -> None:
    old = {"build": "ncc build src/index.ts -o dist", "lint": "eslint ."}
    assert not checks.weakened(old, {**old, "build": "ncc build src/main.ts -o dist --minify"})
    assert not checks.weakened(old, {**old, "lint": "eslint . --max-warnings 0 && prettier -c ."})
    assert "removed" in checks.weakened(old, {"lint": "eslint ."})
    assert "no longer runs" in checks.weakened(old, {**old, "build": "echo ok"})
    assert "no longer runs" in checks.weakened(old, {**old, "lint": "exit 0"})


def test_run_tests_already_covers_one_check() -> None:
    assert checks.compiled_by({"typecheck": "tsc --noEmit", "build": "tsc"}) == "typecheck"
    assert checks.compiled_by({"build": "tsc -p ."}) == "build"
    assert checks.compiled_by({"build": "tsc && vite build"}) == ""
    assert checks.compiled_by({"build": "ncc build src/index.ts"}) == ""


def test_the_entry_file_is_read_from_what_the_project_says() -> None:
    action = "runs:\n  using: 'node24'\n  main: 'dist/index.js'\n"
    assert checks.entry_files("{}", action) == ["dist/index.js"]
    named = '{"main": "./lib/index.js", "bin": {"tool": "./bin/tool.cjs", "b": "x.js"}}'
    assert checks.entry_files(named, "") == ["bin/tool.cjs", "lib/index.js"]
    assert checks.entry_files('{"main": "src/index.ts", "bin": "../up.js"}', "") == []
    assert checks.entry_files("not json", "") == []


def test_a_program_that_stops_doing_anything_is_a_difference() -> None:
    old = Start(entry="dist/index.js", exit_code=1, printed=True)
    said = checks.difference(old, Start(entry="dist/index.js", exit_code=0, printed=False))
    assert "ended with exit code 1 and printed something on the old version" in said
    assert "now it ended with exit code 0 and printed nothing" in said
    assert checks.difference(old, old) == "" and checks.difference(None, old) == ""
    assert "no longer exists" in checks.difference(old, None)
    server = Start(entry="dist/index.js", exit_code=None, printed=True)
    assert "kept running" in checks.difference(server, old)


def test_failing_checks_are_closer_than_failing_tests_and_not_yet_a_pass() -> None:
    build = Bounded(
        1, "Error: TS1479 in src/index.ts\n    at Object.<anonymous> (/x.js:1:2)", False
    )
    one = checks.failures([("build", build)])
    two = checks.failures([("lint", build), ("build", build)])
    assert "1 check that passed before the upgrade fails now: build" in one
    assert "TS1479" in one and "Object.<anonymous>" not in one
    progress = [run_progress(x) for x in ("PASSED", one, two, "FAILED\nTests: 1 failed")]
    assert progress == [(0, 0), (0, 1), (0, 2), (1, 1)]
    assert result_text((0, 2)) == "all tests passing, 2 other checks failing"
    assert result_text((0, 0)) == "all tests passing"


def test_a_long_check_output_keeps_its_start_and_its_end() -> None:
    text = checks.failures([("build", Bounded(1, "FIRST " + "x" * 9_000 + " LAST", False))])
    assert "FIRST" in text and "LAST" in text and len(text) < 3_300


def test_a_linter_that_cannot_read_wardens_files_is_explained() -> None:
    said = Bounded(1, f"/repo/{esm.RESOLVER_FILE}\n  0:0 error Parsing error", False)
    assert "ignores" in esm.lint_note([("lint", said)])
    assert esm.lint_note([("build", said)]) == ""
    assert esm.lint_note([("lint", Bounded(1, "src/a.ts 1:1 error", False))]) == ""
    for text in (esm.RESOLVER, esm.TRANSFORM):  # and most linters are told to skip them
        assert text.startswith("/* eslint-disable */")


def test_the_command_report_says_what_was_put_back() -> None:
    text = shell.report(
        "npm  run build\n", Bounded(2, "boom", False), Undone(["src/a.ts"], True), 9
    )
    assert text.splitlines()[:3] == ["$ npm run build", "exit code 2", "boom"]
    assert "Put back after the command: src/a.ts" in text and "node_modules" in text
    late = shell.report("x", Bounded(124, "", True), Undone([], False), 9)
    assert "stopped after 9 s" in late and "(no output)" in late and "Put back" not in late


def _facts(found: Baseline | None) -> PrFacts:
    return PrFacts(
        repo="o/r",
        renovate_pr=1,
        packages="a 1 -> 2",
        job_id="j",
        files=["src/a.ts"],
        tests="ok: PASSED",
        ci="CI success",
        stats=None,
        sandbox_seconds=1,
        sandbox_usd=0,
        checks=found,
    )


def test_the_pull_request_says_what_was_compared() -> None:
    body = render_pr_body(
        "x",
        _facts(
            Baseline(
                passed=["lint", "build"],
                left_out={"typecheck": "exit code 2"},
                rebuilt=["dist/index.js"],
                start_differs="`node dist/index.js` now does nothing",
            )
        ),
    )
    assert "Passed on the old version and pass now: lint, build" in body
    assert "typecheck (exit code 2)" in body and "`dist/index.js`" in body
    assert body.index("starts differently") < body.index("## What changed")
    lost = render_pr_body("x", _facts(Baseline(passed=["lint"], unverified="SandboxGone")))
    assert "could not repeat" in lost and "pass now" not in lost
    assert "old version" not in render_pr_body("x", _facts(None))


class _Local:
    """Runs the sandbox's scripts on this machine."""

    def run(self, cmd: str, *, cwd: str | None = None, timeout_s: float = 60) -> CommandOutput:
        r = subprocess.run(  # noqa: S603
            ["bash", "-c", cmd],  # noqa: S607
            cwd=cwd,
            capture_output=True,
            text=True,
            timeout=timeout_s,
            check=False,
        )
        return CommandOutput(r.returncode, r.stdout, r.stderr)

    def __getattr__(self, name: str) -> object:
        raise AssertionError(name)


@pytest.mark.skipif(os.name != "posix", reason="needs a POSIX shell with GNU timeout")
def test_a_command_leaves_the_repository_as_it_was(tmp_path: Path) -> None:
    h, repo = _Local(), tmp_path / "repo"
    (repo / "src").mkdir(parents=True)
    (repo / "src/a.ts").write_text("one\n")
    (repo / ".gitignore").write_text("dist\nnode_modules\n")
    git = "git -c user.email=a@b.c -c user.name=x"
    h.run(f"git init -q && git add -A && {git} commit -qm one", cwd=str(repo))
    (repo / "src/a.ts").write_text("saved by the agent\n")
    (repo / "src/new.ts").write_text("new\n")

    def go(command: str, limit: int = 20) -> tuple[Bounded, Undone]:
        return shell.leaving_no_trace(
            h,  # type: ignore[arg-type]
            str(repo),
            lambda: shell.run_bounded(
                h,  # type: ignore[arg-type]
                command,
                cwd=str(repo),
                timeout_s=limit,
                head=50,
                tail=50,
            ),
        )

    done, undone = go(
        "rm src/new.ts; echo x > src/a.ts; echo y > b.ts; mkdir dist; echo d > dist/i.js; "
        f"git checkout -qb other; git add -A; {git} commit -qm two; "
        "echo kept > .warden-scratch/t.js; exit 3"
    )
    assert done.exit_code == 3 and undone.paths == ["b.ts", "src/a.ts", "src/new.ts"]
    assert (repo / "src/a.ts").read_text() == "saved by the agent\n"
    assert (repo / "src/new.ts").exists() and not (repo / "b.ts").exists()
    assert not (repo / "dist").exists() and (repo / ".warden-scratch/t.js").exists()
    assert h.run("git log --oneline | wc -l", cwd=str(repo)).stdout.strip() == "1"
    slow, _ = go("echo hi; sleep 30", 1)
    assert slow.timed_out and slow.output == "hi"
    with pytest.raises(shell.RestoreFailed):
        go("rm -rf .git")


def test_a_command_is_recorded_whole() -> None:
    long = "node -e '" + "x" * 900 + "' && git log --all"
    call = ToolCall(id="c", name="run_command", arguments={"command": long})
    agents_copy = shell.report(long, Bounded(0, "y" * 2_000, False), Undone([], False), 9)
    assert "git log" not in agents_copy
    kept = _for_audit(call, agents_copy)
    assert "git log --all" in kept and "exit code 0" in kept and len(kept) < 1_500
    assert len(_for_audit(ToolCall(id="c", name="run_tests"), "z" * 900)) == 200


def test_only_the_jobs_own_branches_are_fetched() -> None:
    command = clone_command(RepoSpec("https://github.com/o/r.git", "a" * 40, "main"))
    assert "git clone" not in command and "remote add -t main origin" in command
    assert f"origin {'a' * 40} +refs/heads/main:refs/remotes/origin/main" in command


@pytest.mark.skipif(os.name != "posix", reason="needs a POSIX shell")
def test_other_branches_cannot_be_read_in_the_sandbox(tmp_path: Path) -> None:
    h, upstream = _Local(), tmp_path / "up"
    upstream.mkdir()
    git = "git -c user.email=a@b.c -c user.name=x"
    made = h.run(
        "git init -q -b base && git config uploadpack.allowAnySHA1InWant true && "
        f"{git} commit -q --allow-empty -m start && git checkout -q -b upgrade && "
        f"{git} commit -q --allow-empty -m bump && git checkout -q -b main base && "
        f"{git} commit -q --allow-empty -m 'the real fix'",
        cwd=str(upstream),
    )
    assert made.exit_code == 0, made.stderr
    sha = h.run("git rev-parse upgrade", cwd=str(upstream)).stdout.strip()
    command = clone_command(RepoSpec("https://github.com/o/r.git", sha, "base"))
    where = tmp_path / "repo"
    command = command.replace("https://github.com/o/r.git", f"file://{upstream}")
    out = h.run(command.replace("/home/user/repo", str(where)))
    assert out.exit_code == 0, out.stderr
    log = h.run("git log --all --format=%s", cwd=str(where)).stdout.split("\n")
    assert sorted(filter(None, log)) == ["bump", "start"]  # and not "the real fix"
    assert h.run("git merge-base HEAD origin/base", cwd=str(where)).exit_code == 0
