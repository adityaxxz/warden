"""D-65: recognising a package Jest cannot load, and what Warden says about it. The setup script
was checked with real Jest in containers (docs/DECISIONS.md); here it only has to stay whole."""

import json

import pytest

from warden.agent.loop import forget_after_tests
from warden.upgrade import esm
from warden.upgrade.pr_body import PrFacts, render_pr_body

NOT_FOUND = """FAIL tests/index.test.ts
  \u25cf Test suite failed to run
    Cannot find module '@acme/core' from 'src/index.ts'
Test Suites: 1 failed, 1 total
"""
NOT_PARSED = """FAIL tests/index.test.ts
    Details:
    /home/user/repo/node_modules/@acme/core/lib/core.js:10
    import { issue } from './command.js';
    SyntaxError: Cannot use import statement outside a module
Test Suites: 1 failed, 1 total
"""
CHAIN = ["@acme/core", "@acme/io"]


def test_a_load_error_is_told_from_other_failures() -> None:
    assert esm.cannot_load(NOT_FOUND) and esm.cannot_load(NOT_PARSED)
    # a file of the project itself, a plain failing test, and another runner
    assert not esm.cannot_load(NOT_FOUND.replace("@acme/core", "./missing"))
    assert not esm.cannot_load("Test Suites: 1 failed\nexpect(received).toBe(expected)")
    assert not esm.cannot_load("vitest: Cannot find module '@acme/core'")


def test_only_errors_about_the_chain_count() -> None:
    assert esm.chain_errors(NOT_FOUND, CHAIN) == {"@acme/core"}
    assert esm.chain_errors(NOT_PARSED, CHAIN) == {"@acme/core/lib/core.js"}
    other = NOT_FOUND.replace("@acme/core", "winston")  # a package that is simply not installed
    assert esm.cannot_load(other) and not esm.chain_errors(other, CHAIN)
    assert not esm.chain_errors(NOT_FOUND, []) and not esm.chain_errors("all fine", CHAIN)
    # the next problem is not the first one again: the setup is kept
    moved_on = NOT_FOUND.replace("@acme/core", "@acme/core/dropped-path")
    assert not esm.chain_errors(NOT_FOUND, CHAIN) & esm.chain_errors(moved_on, CHAIN)


def test_the_agent_is_told_what_changed_or_what_to_do() -> None:
    done = esm.EsmSetup(packages=CHAIN, engines=">=18", files={"jest.config.ts": "x"})
    note = esm.applied_note(done)
    assert "@acme/core, @acme/io" in note and "jest.config.ts" in note
    assert "Node 20.19, 22.12 or newer" in note and '">=18"' in note

    left = esm.EsmSetup(packages=CHAIN, reason="it is a function", lines=["resolver: 'r'"])
    advice = esm.advice_note(left)
    assert esm.RESOLVER in advice and esm.TRANSFORM in advice and "  resolver: 'r'" in advice
    assert len(advice) < 3_000  # fits a tool result beside a shortened report
    assert "it is a function" in esm.summary(left, False)
    assert "undone" in esm.summary(done, False) and "set up for 2" in esm.summary(done, True)


def test_the_script_and_helpers_are_whole() -> None:
    assert esm.SETUP.count("say({") >= 5 and "process.argv[2]" in esm.SETUP
    assert "module.exports" in esm.RESOLVER and "transpileModule" in esm.TRANSFORM
    # nothing in it knows a package (D-59)
    for name in ("@actions", "chokidar", "chalk", "nestjs", "connect-redis"):
        assert name not in esm.SETUP + esm.RESOLVER + esm.TRANSFORM


def test_files_warden_rewrote_may_be_read_again() -> None:
    seen = {"read_file" + json.dumps({"path": "package.json"}): 3, "read_guide{}": 4}
    forget_after_tests(seen, "PASSED")
    assert len(seen) == 2
    forget_after_tests(seen, "FAILED\nWarden: Jest could not load x. Warden set Jest up for them")
    assert list(seen) == ["read_guide{}"]


def test_the_reviewer_reads_about_the_setup_in_the_pull_request() -> None:
    def body(files: list[str]) -> str:
        return render_pr_body(
            "Fixed.",
            PrFacts(
                repo="o/r",
                renovate_pr=1,
                packages="x 1 -> 2",
                job_id="j",
                files=files,
                tests=None,
                ci=None,
                stats=None,
                sandbox_seconds=0,
                sandbox_usd=0,
            ),
        )

    assert "Warden set Jest up" in body([esm.RESOLVER_FILE, "package.json"])
    assert "Warden set Jest up" not in body(["package.json"])


@pytest.mark.parametrize(
    ("spec", "old"),
    [
        (">=18", True),
        ("^18.0.0 || ^20.0.0", True),
        ("v18.12.0", True),  # .nvmrc
        ("<22", True),
        (">=18 <23", True),
        ("18 - 22", True),
        (">=20", False),
        ("20.x || 22.x", False),
        ("^24.15.0", False),
        ("*", False),  # says nothing: the pull request asks instead
        ("", False),
        ("lts/iron", False),
    ],
)
def test_which_projects_say_they_run_on_a_node_that_cannot_load_them(spec: str, old: bool) -> None:
    assert esm.too_old(spec) is old


def test_the_warning_says_what_the_project_says() -> None:
    assert "does not say which Node version" in esm.node_warning("", "")
    assert 'runs on Node ">=20"' in esm.node_warning(">=20", ">=20")
    raised = esm.node_warning(">=18", ">=20.19.0")
    assert 'raises the project\'s Node version from ">=18" to ">=20.19.0"' in raised
    refusal = esm.node_refusal(">=18", "@acme/core")
    assert "Jest hides it" in refusal and "status failed" in refusal
