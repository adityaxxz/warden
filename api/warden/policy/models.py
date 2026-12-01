"""Schema of `.warden/policy.yaml` (D-06) and the gate's decision type.

    version: 1
    deny:
      - id: no-push-main
        tools: git_push
        branches: [main, "release/*"]
        reason: Never push to the default branch.
    ask:
      - id: approve-major-pr
        tools: open_pr
        bump: major
    allow:
      - id: push-warden-branches
        tools: [git_push, open_pr, post_comment]
        branches: "warden/*"
    budget:
      max_steps: 20
      max_tokens: 100000

A rule matches when its tool matches and every condition it sets matches (AND); a list inside one
condition matches if any entry matches (OR). Precedence: any matching deny wins, then ask, then
allow. A side-effecting tool that no rule allows is denied.
"""

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

Outcome = Literal["allow", "ask", "deny"]
Bump = Literal["major", "minor", "patch"]


def _as_list(value: object) -> object:
    """Let single values be written without brackets: `tools: git_push`."""
    return [value] if isinstance(value, str | int) else value


class Rule(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: str = Field(min_length=1, max_length=100, pattern=r"^[A-Za-z0-9_.:-]+$")
    # Tool names, or "*" for every tool.
    tools: list[str] = Field(min_length=1)
    # Globs on the call's `branch` argument (git_push, open_pr).
    branches: list[str] | None = None
    # Globs on the file a call targets (read_file, write_file), or for git_push / open_pr on any
    # file changed relative to the default branch. `**` crosses directories, `*` does not.
    paths: list[str] | None = None
    # The job's dependency bump type.
    bump: list[Bump] | None = None
    # Matches when more than this many files differ from the default branch.
    files_changed_over: int | None = Field(default=None, ge=0)
    reason: str | None = None

    _lists = field_validator("tools", "branches", "paths", "bump", mode="before")(_as_list)


class Budget(BaseModel):
    """Caps for one job. They can only tighten the configured caps, never loosen them."""

    model_config = ConfigDict(extra="forbid")

    max_steps: int | None = Field(default=None, ge=1)
    max_tokens: int | None = Field(default=None, ge=1)


class Policy(BaseModel):
    model_config = ConfigDict(extra="forbid")

    version: Literal[1] = 1
    deny: list[Rule] = Field(default_factory=list[Rule])
    ask: list[Rule] = Field(default_factory=list[Rule])
    allow: list[Rule] = Field(default_factory=list[Rule])
    budget: Budget = Field(default_factory=Budget)


class Decision(BaseModel):
    outcome: Outcome
    # The rule that decided, or a `builtin:` id for Warden's own defaults.
    rule_id: str
    reason: str
