"""The gate's decisions: every condition type, precedence, defaults and Warden's built-ins."""

from typing import Any

import pytest

from warden.policy import GateContext, Policy, evaluate, load_policy
from warden.policy.evaluator import glob_match


def _policy(text: str) -> Policy:
    return load_policy(text).policy


def _decide(policy: Policy, tool: str, ctx: GateContext | None = None, **args: Any):
    return evaluate(policy, tool, args, ctx or GateContext())


EMPTY = Policy()

# --- globs ------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("pattern", "value", "expected"),
    [
        ("main", "main", True),
        ("main", "main2", False),
        ("warden/*", "warden/fix-lodash", True),
        ("warden/*", "warden/a/b", False),  # * stays within one segment
        ("release/**", "release/1.x/hotfix", True),
        (".github/workflows/**", ".github/workflows/ci.yml", True),
        ("src/*.ts", "src/a.ts", True),
        ("src/*.ts", "src/deep/a.ts", False),
        ("src/**/*.ts", "src/a.ts", True),  # **/ may match nothing
        ("src/**/*.ts", "src/deep/er/a.ts", True),
        ("file?.ts", "file1.ts", True),
        ("file?.ts", "file/.ts", False),
        ("a.b", "aXb", False),  # dots are literal, not regex
        ("**", "anything/at/all", True),
    ],
)
def test_glob_semantics(pattern: str, value: str, expected: bool) -> None:
    assert glob_match(pattern, value) is expected


# --- defaults and built-ins -------------------------------------------------------------------


@pytest.mark.parametrize("tool", ["read_file", "write_file", "search_code", "run_tests"])
def test_read_only_and_workspace_tools_are_allowed_by_default(tool: str) -> None:
    d = _decide(EMPTY, tool, path="src/a.ts")
    assert (d.outcome, d.rule_id) == ("allow", "builtin:default-allow")


@pytest.mark.parametrize("tool", ["git_push", "open_pr", "post_comment"])
def test_side_effecting_tools_are_denied_unless_a_rule_allows_them(tool: str) -> None:
    d = _decide(EMPTY, tool, branch="warden/x")
    assert (d.outcome, d.rule_id) == ("deny", "builtin:default-deny")
    assert "no policy rule allows it" in d.reason


def test_unknown_tool_is_denied() -> None:
    assert _decide(EMPTY, "delete_repo").outcome == "deny"


def test_finish_is_always_allowed_even_under_a_deny_all_rule() -> None:
    p = _policy("deny:\n  - id: nothing\n    tools: '*'\n")
    assert _decide(p, "finish", status="succeeded", summary="x").rule_id == "builtin:finish"


def test_agent_can_never_write_policy_files_even_if_allowed() -> None:
    p = _policy("allow:\n  - id: anything\n    tools: '*'\n")
    d = _decide(p, "write_file", path=".warden/policy.yaml", content="allow: everything")
    assert (d.outcome, d.rule_id) == ("deny", "builtin:protect-policy")
    assert _decide(p, "read_file", path=".warden/policy.yaml").outcome == "allow"


# --- conditions ---------------------------------------------------------------------------------

BRANCHES = _policy("""
deny:
  - id: no-main
    tools: git_push
    branches: [main, "release/*"]
    reason: Never push to the default branch.
allow:
  - id: warden-branches
    tools: [git_push, open_pr]
    branches: "warden/*"
""")


def test_branch_rules() -> None:
    d = _decide(BRANCHES, "git_push", branch="main")
    assert (d.outcome, d.rule_id, d.reason) == (
        "deny",
        "no-main",
        "Never push to the default branch.",
    )
    assert _decide(BRANCHES, "git_push", branch="release/2.0").rule_id == "no-main"
    assert _decide(BRANCHES, "git_push", branch="warden/fix").rule_id == "warden-branches"
    # Not matched by any rule: falls through to the side-effect default.
    assert _decide(BRANCHES, "git_push", branch="feature/x").rule_id == "builtin:default-deny"
    # A branch condition never matches a call without a branch argument.
    assert _decide(BRANCHES, "post_comment", pr_number=1, body="x").rule_id == (
        "builtin:default-deny"
    )


PATHS = _policy("""
deny:
  - id: no-workflows
    tools: ["*"]
    paths: ".github/workflows/**"
allow:
  - id: pushes
    tools: [git_push]
""")


def test_path_rules_apply_to_file_tools_and_to_pushed_changes() -> None:
    assert _decide(PATHS, "write_file", path=".github/workflows/ci.yml", content="").outcome == (
        "deny"
    )
    assert _decide(PATHS, "write_file", path="src/a.ts", content="").outcome == "allow"
    touched = GateContext(changed_files=["src/a.ts", ".github/workflows/ci.yml"])
    clean = GateContext(changed_files=["src/a.ts"])
    assert _decide(PATHS, "git_push", touched, branch="warden/x").rule_id == "no-workflows"
    assert _decide(PATHS, "git_push", clean, branch="warden/x").rule_id == "pushes"
    # Tools without a path and outside push/PR have no target paths, so path rules skip them.
    assert _decide(PATHS, "run_tests", touched).outcome == "allow"


BUMP = _policy("""
ask:
  - id: approve-major
    tools: open_pr
    bump: major
allow:
  - id: prs
    tools: open_pr
""")


@pytest.mark.parametrize(
    ("bump", "outcome"),
    [("major", "ask"), ("minor", "allow"), ("patch", "allow"), (None, "allow")],
)
def test_bump_rules(bump: Any, outcome: str) -> None:
    ctx = GateContext(bump=bump)
    assert _decide(BUMP, "open_pr", ctx, branch="w/x", title="t", body="b").outcome == outcome


SIZE = _policy("""
ask:
  - id: big
    tools: [git_push, write_file]
    files_changed_over: 2
allow:
  - id: pushes
    tools: git_push
""")


def test_files_changed_threshold_counts_the_pending_write() -> None:
    two = GateContext(changed_files=["a.ts", "b.ts"])
    three = GateContext(changed_files=["a.ts", "b.ts", "c.ts"])
    assert _decide(SIZE, "git_push", two, branch="w/x").rule_id == "pushes"  # 2 is not over 2
    assert _decide(SIZE, "git_push", three, branch="w/x").rule_id == "big"
    # Writing a third file would make it 3; rewriting an already changed one would not.
    assert _decide(SIZE, "write_file", two, path="c.ts", content="").rule_id == "big"
    assert _decide(SIZE, "write_file", two, path="a.ts", content="").outcome == "allow"


def test_all_conditions_must_match() -> None:
    p = _policy("""
ask:
  - id: major-and-big
    tools: open_pr
    bump: major
    files_changed_over: 1
allow:
  - id: prs
    tools: open_pr
""")
    args: dict[str, Any] = {"branch": "w/x", "title": "t", "body": "b"}
    small_major = GateContext(bump="major", changed_files=["a"])
    big_minor = GateContext(bump="minor", changed_files=["a", "b"])
    big_major = GateContext(bump="major", changed_files=["a", "b"])
    assert evaluate(p, "open_pr", args, small_major).rule_id == "prs"
    assert evaluate(p, "open_pr", args, big_minor).rule_id == "prs"
    assert evaluate(p, "open_pr", args, big_major).rule_id == "major-and-big"


# --- precedence -------------------------------------------------------------------------------


def test_deny_beats_ask_beats_allow_regardless_of_file_order() -> None:
    p = _policy("""
allow:
  - id: allow-all
    tools: '*'
ask:
  - id: ask-push
    tools: git_push
deny:
  - id: deny-main
    tools: git_push
    branches: main
""")
    assert _decide(p, "git_push", branch="main").rule_id == "deny-main"
    assert _decide(p, "git_push", branch="warden/x").rule_id == "ask-push"
    assert _decide(p, "open_pr", branch="warden/x", title="t", body="b").rule_id == "allow-all"


def test_first_matching_rule_in_a_section_names_the_decision() -> None:
    p = _policy("""
deny:
  - id: first
    tools: git_push
  - id: second
    tools: '*'
""")
    assert _decide(p, "git_push", branch="x").rule_id == "first"
    assert _decide(p, "open_pr", branch="x", title="t", body="b").rule_id == "second"


def test_rule_without_reason_gets_a_default_reason() -> None:
    p = _policy("ask:\n  - id: a\n    tools: open_pr\n")
    assert _decide(p, "open_pr", branch="x", title="t", body="b").reason == "ask rule"


def test_decisions_are_deterministic() -> None:
    ctx = GateContext(bump="major", changed_files=["a.ts"])
    first = [_decide(BRANCHES, "git_push", ctx, branch=b) for b in ("main", "warden/x", "x")]
    again = [_decide(BRANCHES, "git_push", ctx, branch=b) for b in ("main", "warden/x", "x")]
    assert first == again
