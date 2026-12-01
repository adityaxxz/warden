"""Policy file loading: valid files, empty files, and errors that point at the exact field."""

import pytest

from warden.policy.loader import NO_POLICY_HASH, PolicyError, load_policy, policy_hash

FULL = """
version: 1
deny:
  - id: no-push-main
    tools: git_push
    branches: [main, "release/*"]
    reason: Never push to the default branch.
  - id: no-workflow-edits
    tools: ["*"]
    paths: ".github/workflows/**"
ask:
  - id: approve-major-pr
    tools: open_pr
    bump: major
  - id: big-change
    tools: [git_push, open_pr]
    files_changed_over: 20
allow:
  - id: warden-branches
    tools: [git_push, open_pr, post_comment]
    branches: "warden/*"
budget:
  max_steps: 20
  max_tokens: 100000
"""


def test_full_policy_parses_with_single_values_promoted_to_lists() -> None:
    loaded = load_policy(FULL)
    p = loaded.policy
    assert [r.id for r in p.deny] == ["no-push-main", "no-workflow-edits"]
    assert p.deny[0].tools == ["git_push"]
    assert p.deny[0].branches == ["main", "release/*"]
    assert p.deny[1].paths == [".github/workflows/**"]
    assert p.ask[0].bump == ["major"]
    assert p.ask[1].files_changed_over == 20
    assert p.allow[0].branches == ["warden/*"]
    assert p.budget.max_steps == 20 and p.budget.max_tokens == 100_000
    assert loaded.hash == policy_hash(FULL) and len(loaded.hash) == 64


@pytest.mark.parametrize("text", [None, "", "   \n", "# only a comment\n"])
def test_missing_or_empty_policy_is_an_empty_policy(text: str | None) -> None:
    loaded = load_policy(text)
    assert loaded.policy.deny == loaded.policy.ask == loaded.policy.allow == []
    assert loaded.policy.budget.max_steps is None
    if text is None:
        assert loaded.hash == NO_POLICY_HASH


def test_hash_tracks_the_exact_file_text() -> None:
    assert policy_hash(FULL) == policy_hash(FULL)
    assert policy_hash(FULL) != policy_hash(FULL + "\n")


@pytest.mark.parametrize(
    ("text", "message"),
    [
        ("deny: [\n  - id: x", r"\.warden/policy\.yaml: .* at line \d+, column \d+"),
        ("- just\n- a list\n", "top level must be a mapping"),
        ("version: 2\n", r"version: Input should be 1"),
        ("denny: []\n", r"denny: Extra inputs are not permitted"),
        (
            "deny:\n  - id: a\n    tools: git_push\n    branhces: main\n",
            r"deny\[0\]\.branhces: Extra inputs are not permitted",
        ),
        ("allow:\n  - tools: git_push\n", r"allow\[0\]\.id: Field required"),
        ("allow:\n  - id: a\n    tools: []\n", r"allow\[0\]\.tools: List should have at least 1"),
        ("ask:\n  - id: a\n    tools: open_pr\n    bump: huge\n", r"ask\[0\]\.bump\[0\]: Input"),
        (
            "ask:\n  - id: a\n    tools: open_pr\n    files_changed_over: -1\n",
            r"ask\[0\]\.files_changed_over: Input should be greater than or equal to 0",
        ),
        ("budget:\n  max_steps: 0\n", r"budget\.max_steps: Input should be greater than or equal"),
        ("deny:\n  - id: 'bad id'\n    tools: git_push\n", r"deny\[0\]\.id: String should match"),
        (
            "deny:\n  - id: a\n    tools: git_pussh\n",
            r"deny\[0\]\.tools: unknown tool 'git_pussh'\. Known: read_file, .* or '\*'",
        ),
        (
            "deny:\n  - id: dup\n    tools: git_push\nallow:\n  - id: dup\n    tools: open_pr\n",
            r"allow\[0\]\.id: duplicate rule id 'dup' \(also used at deny\[0\]\)",
        ),
    ],
)
def test_errors_name_the_problem_and_the_field(text: str, message: str) -> None:
    with pytest.raises(PolicyError, match=message):
        load_policy(text)
