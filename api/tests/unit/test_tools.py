"""Tool specs and the in-memory fake repo: no database, no DBOS."""

from typing import Any

import pytest

from warden.tools.fake import MAX_SEARCH_MATCHES, FakeRepo
from warden.tools.specs import TOOLS, ToolArgsError, parse_args, tool_specs


def _repo() -> FakeRepo:
    return FakeRepo(
        {"src/a.ts": "import x from 'lodash';\nx.pluck(y);\n", "README.md": "hello\n"},
        test_expectations={"src/a.ts": "x.map("},
    )


def _run(repo: FakeRepo, name: str, key: str | None = None, **raw: Any):
    return repo.execute(name, parse_args(name, raw), key)


# --- specs ------------------------------------------------------------------------------------


def test_the_planned_tools_exist_plus_finish() -> None:
    assert set(TOOLS) == {
        "read_file",
        "write_file",
        "replace_in_file",  # 3.4 (D-27): exact, unique edits
        "search_code",
        "run_tests",
        "git_push",
        "open_pr",
        "post_comment",
        "wait_for_ci",  # 3.3: read-only; the workflow does the durable wait
        "read_release_notes",  # 3.4: from the Renovate PR body, paged
        "read_guide",  # D-30: official migration guide, by section
        "api_lookup",  # D-30: the new version's type definitions
        "resolve_item",  # D-37: item phase only
        "check_behaviour",  # D-40: only for jobs with a behaviour snapshot
        "run_command",  # D-66: only for jobs that may run commands
        "finish",
    }
    assert {n for n, t in TOOLS.items() if t.side_effecting} == {
        "git_push",
        "open_pr",
        "post_comment",
    }


@pytest.mark.parametrize("name", list(TOOLS))
def test_schema_matches_argument_model(name: str) -> None:
    tool = TOOLS[name]
    fields = tool.args_model.model_fields
    params = tool.parameters
    assert params["type"] == "object"
    assert set(params["properties"]) == set(fields)
    assert set(params["required"]) == {n for n, f in fields.items() if f.is_required()}


def test_specs_are_compact() -> None:
    # Every tool spec goes into every prompt, so keep them small (context budget D-04).
    total_chars = sum(len(str(s.model_dump())) for s in tool_specs())
    # 3,600 since D-30 added read_guide and api_lookup (about 500 characters together).
    # 3,800 since D-58 lets read_file show some lines of a file (about 200).
    assert total_chars < 3_800, total_chars
    assert "resolve_item" not in {s.name for s in tool_specs()}  # the agent loop never sees it
    assert "check_behaviour" not in {s.name for s in tool_specs()}
    assert "check_behaviour" in {s.name for s in tool_specs(behaviour=True)}
    item = tool_specs(frozenset({"replace_in_file", "resolve_item"}))
    assert [s.name for s in item] == ["replace_in_file", "resolve_item"]


def test_unknown_tool_and_bad_arguments_give_readable_errors() -> None:
    with pytest.raises(ToolArgsError, match="unknown tool 'delete_repo'"):
        parse_args("delete_repo", {})
    with pytest.raises(
        ToolArgsError, match="invalid arguments for read_file: path: Field required"
    ):
        parse_args("read_file", {})
    with pytest.raises(ToolArgsError, match="nope: Extra inputs are not permitted"):
        parse_args("read_file", {"path": "a", "nope": 1})


# --- read-only and workspace tools ------------------------------------------------------------


def test_read_write_and_search() -> None:
    repo = _repo()
    assert _run(repo, "read_file", path="README.md").output == "hello\n"
    missing = _run(repo, "read_file", path="nope.ts")
    assert not missing.ok and "no such file" in missing.output

    assert _run(repo, "write_file", path="src/b.ts", content="x.pluck(z)").ok
    found = _run(repo, "search_code", query="pluck").output
    assert found.splitlines() == ["src/a.ts:2: x.pluck(y);", "src/b.ts:1: x.pluck(z)"]
    assert _run(repo, "search_code", query="zzz").output == "no matches"


def test_search_caps_matches() -> None:
    repo = FakeRepo({"big.ts": "hit\n" * 50})
    out = _run(repo, "search_code", query="hit").output.splitlines()
    assert len(out) == MAX_SEARCH_MATCHES + 1
    assert out[-1] == f"... {50 - MAX_SEARCH_MATCHES} more matches"


def test_run_tests_follows_expectations() -> None:
    repo = _repo()
    assert _run(repo, "run_tests").output.startswith("FAILED")
    _run(repo, "write_file", path="src/a.ts", content="x.map(y)")
    assert _run(repo, "run_tests").output == "PASSED (1 checks)"


# --- side effects and idempotency --------------------------------------------------------------


def test_side_effecting_tools_require_a_key() -> None:
    repo = _repo()
    out = _run(repo, "git_push", None, branch="warden/fix")
    assert not out.ok and "idempotency key" in out.output
    assert repo.effects == [] and "warden/fix" not in repo.branches


def test_same_key_applies_the_effect_once() -> None:
    repo = _repo()
    first = _run(repo, "open_pr", "k0", branch="main", title="t", body="b")
    assert not first.ok  # opening from the default branch fails and changes nothing

    assert _run(repo, "git_push", "k1", branch="warden/fix").ok
    pr = _run(repo, "open_pr", "k2", branch="warden/fix", title="Fix", body="Body")
    again = _run(repo, "open_pr", "k2", branch="warden/fix", title="Fix", body="Body")

    assert pr.output == again.output == "opened PR #1 from warden/fix"
    assert again.replayed and not pr.replayed
    assert len(repo.prs) == 1
    assert [c.key for c in repo.attempts] == ["k0", "k1", "k2", "k2"]
    assert [c.key for c in repo.effects] == ["k1", "k2"]


def test_push_snapshots_the_working_tree_and_comments_need_a_pr() -> None:
    repo = _repo()
    _run(repo, "write_file", path="src/a.ts", content="fixed")
    _run(repo, "git_push", "k1", branch="warden/fix")
    _run(repo, "write_file", path="src/a.ts", content="later edit")
    assert repo.branches["warden/fix"]["src/a.ts"] == "fixed"
    assert repo.branches["main"]["src/a.ts"].startswith("import x")

    assert not _run(repo, "post_comment", "k2", pr_number=9, body="hi").ok
    _run(repo, "open_pr", "k3", branch="warden/fix", title="t", body="b")
    assert _run(repo, "post_comment", "k4", pr_number=1, body="hi").ok
    assert repo.prs[1].comments == ["hi"]
