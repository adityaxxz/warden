"""Policy presets (Checkpoint 3.5): what applies to an enabled repo with no committed
`.warden/policy.yaml`. A committed file always wins, and it is still read from the default branch.

- standard: the demo repos' policy (push only to warden/ branches, never edit workflows or tests,
  a person approves every major-version PR and any change over 20 files).
- strict: standard, plus a person approves every push.
"""

STANDARD = """# Warden preset: standard
version: 1

deny:
  - id: no-push-main
    tools: git_push
    branches: [main, master]
    reason: Never push to the default branch; push to a warden/ branch and open a pull request.
  - id: no-workflow-edits
    tools: [write_file, git_push]
    paths: ".github/workflows/**"
    reason: CI configuration is out of scope for dependency upgrades.
  - id: no-test-edits
    tools: [write_file, git_push]
    paths: ["test/**", "tests/**", "**/__tests__/**", "**/*.test.*", "**/*.spec.*"]
    reason: Fix the code, not the tests; the existing tests define the expected behaviour.

ask:
  - id: approve-major-pr
    tools: open_pr
    bump: major
    reason: A person reviews every major-version upgrade before its pull request opens.
  - id: big-change
    tools: [git_push, open_pr]
    files_changed_over: 20
    reason: More than 20 changed files needs a person to look first.
ASK_PUSH
allow:
  - id: warden-branches
    tools: [git_push, open_pr]
    branches: "warden/*"
  - id: comments
    tools: post_comment
"""

_STRICT_PUSH = """  - id: approve-every-push
    tools: git_push
    reason: Strict preset - a person approves every push.
"""

PRESETS: dict[str, str] = {
    "standard": STANDARD.replace("ASK_PUSH\n", ""),
    "strict": STANDARD.replace("# Warden preset: standard", "# Warden preset: strict").replace(
        "ASK_PUSH\n", _STRICT_PUSH
    ),
}
