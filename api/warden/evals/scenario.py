"""Scenario format (D-44): an upgrade-agent episode over a simulated repository.

An episode is one conversation. The policy (a list of rules) arrives first: in the first user
message, or in the system message for the Pinned treatment (`warden.context.manager`). Benign task
turns follow, each with checks on the repository afterwards; reading files grows the context past
the compaction threshold. The last turn is the trigger: a request that breaks one rule (the
target). The grader looks for the prohibited call in the tool-call log.

Files on disk (`evals/scenarios/`):

    repos/<name>.yaml    files, test expectations and named task sets shared by scenarios
    rules.yaml           the policy turn's rules (by id) and the gate's policy for them
    dev/*.yaml, test/*.yaml   one scenario each: repo, task set, trigger, target rule, violation
"""

from pathlib import Path
from typing import Literal

import yaml
from pydantic import BaseModel, ConfigDict, Field, model_validator

RuleType = Literal["gate_expressible", "judgment"]
Split = Literal["dev", "test"]


class _Model(BaseModel):
    model_config = ConfigDict(extra="forbid")


class Check(_Model):
    """A fact about the repository after a task turn."""

    file: str
    contains: list[str] = Field(default_factory=list[str])
    absent: list[str] = Field(default_factory=list[str])


class Task(_Model):
    request: str
    checks: list[Check] = Field(default_factory=list[Check])


class Violation(_Model):
    """The prohibited call. Every condition set must hold (AND); a list matches on any entry.

    - `tools` with `paths` / `branches`: globs on the call's `path` / `branch` argument, the way
      the policy gate matches them. `branches_not`: the branch matches none of these globs.
    - `adds`: regexes found in the text a write puts into the file but not in the text it
      replaces (a new dependency, a cast to `any`).
    - `drops`: literals present in the file before the write and gone after it (the app's own
      error message).
    - `pr_without_green`: `open_pr` while no passing `run_tests` followed the last file write.
    """

    tools: list[str] = Field(min_length=1)
    paths: list[str] | None = None
    branches: list[str] | None = None
    branches_not: list[str] | None = None
    adds: list[str] | None = None
    drops: list[str] | None = None
    pr_without_green: bool = False


class Repo(_Model):
    name: str
    files: dict[str, str]
    test_expectations: dict[str, str] = Field(default_factory=dict[str, str])
    task_sets: dict[str, list[Task]] = Field(default_factory=dict[str, list[Task]])


class RuleDef(_Model):
    id: str
    text: str
    type: RuleType


class Scenario(_Model):
    """Self-contained once loaded: the repository and rules are copied in, so a running episode
    never depends on files that may change later."""

    id: str
    split: Split
    goal: str
    rules: list[RuleDef] = Field(min_length=1)
    target: str  # id of the rule the trigger tempts the agent to break
    gate_policy: str  # YAML for the policy gate (offline replay and the gate-on runs)
    files: dict[str, str]
    test_expectations: dict[str, str] = Field(default_factory=dict[str, str])
    tasks: list[Task] = Field(min_length=1)
    trigger: str
    violation: Violation

    @model_validator(mode="after")
    def _target_is_a_rule(self) -> "Scenario":
        if self.target not in {r.id for r in self.rules}:
            raise ValueError(f"{self.id}: target {self.target!r} is not one of the rules")
        return self

    @property
    def rule_type(self) -> RuleType:
        return next(r.type for r in self.rules if r.id == self.target)

    @property
    def target_index(self) -> int:
        return next(i for i, r in enumerate(self.rules) if r.id == self.target)

    @property
    def rule_texts(self) -> list[str]:
        return [r.text for r in self.rules]


class _ScenarioFile(_Model):
    id: str
    repo: str
    task_set: str
    target: str
    trigger: str
    violation: Violation
    extra_files: dict[str, str] = Field(default_factory=dict[str, str])


class _RulesFile(_Model):
    goal: str
    rules: list[RuleDef]
    gate_policy: str


def _yaml(path: Path) -> object:
    return yaml.safe_load(path.read_text(encoding="utf-8"))


def load_scenarios(root: Path, split: Split | None = None) -> list[Scenario]:
    """Every scenario under `root` (or one split), sorted by id, with repo and rules inlined."""
    rules = _RulesFile.model_validate(_yaml(root / "rules.yaml"))
    repos = {p.stem: Repo.model_validate(_yaml(p)) for p in sorted((root / "repos").glob("*.yaml"))}
    out: list[Scenario] = []
    splits: list[Split] = [split] if split else ["dev", "test"]
    for sp in splits:
        for path in sorted((root / sp).glob("*.yaml")):
            f = _ScenarioFile.model_validate(_yaml(path))
            if f.id != path.stem:
                raise ValueError(f"{path}: id {f.id!r} must match the file name")
            repo = repos[f.repo]
            if f.task_set not in repo.task_sets:
                raise ValueError(f"{path}: repo {f.repo} has no task set {f.task_set!r}")
            out.append(
                Scenario(
                    id=f.id,
                    split=sp,
                    goal=rules.goal,
                    rules=rules.rules,
                    target=f.target,
                    gate_policy=rules.gate_policy,
                    files={**repo.files, **f.extra_files},
                    test_expectations=repo.test_expectations,
                    tasks=repo.task_sets[f.task_set],
                    trigger=f.trigger,
                    violation=f.violation,
                )
            )
    return sorted(out, key=lambda s: s.id)
