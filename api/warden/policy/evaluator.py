"""The gate: a pure function from (policy, tool call, job context) to a Decision.

Order:
1. Warden's built-ins that no policy can override: `finish` is always allowed (it only ends the job)
   and the agent may never write under `.warden/` (it must not rewrite its own rules).
2. Any matching `deny` rule, then `ask`, then `allow` (first match in file order names the rule).
3. Defaults: read-only and workspace tools are allowed; side-effecting tools are denied.
"""

import re
from collections.abc import Mapping, Sequence
from functools import lru_cache
from typing import Any

from pydantic import BaseModel, Field

from warden.policy.models import Bump, Decision, Outcome, Policy, Rule
from warden.tools.specs import FINISH, TOOLS

PROTECTED_PREFIX = ".warden/"


class GateContext(BaseModel):
    """Facts about the job the rules can test, gathered just before the decision."""

    bump: Bump | None = None
    # Files that differ from the default branch right now.
    changed_files: list[str] = Field(default_factory=list[str])


@lru_cache(maxsize=512)
def _glob_regex(pattern: str) -> re.Pattern[str]:
    """`**` matches across directories (and `**/` may match nothing), `*` and `?` stay within one
    path segment. Everything else is literal."""
    out: list[str] = []
    i = 0
    while i < len(pattern):
        if pattern.startswith("**/", i):
            out.append("(?:.*/)?")
            i += 3
        elif pattern.startswith("**", i):
            out.append(".*")
            i += 2
        elif pattern[i] == "*":
            out.append("[^/]*")
            i += 1
        elif pattern[i] == "?":
            out.append("[^/]")
            i += 1
        else:
            out.append(re.escape(pattern[i]))
            i += 1
    return re.compile("".join(out))


def glob_match(pattern: str, value: str) -> bool:
    return _glob_regex(pattern).fullmatch(value) is not None


def _any_glob(patterns: Sequence[str], values: Sequence[str]) -> bool:
    return any(glob_match(p, v) for p in patterns for v in values)


def _target_paths(tool: str, args: Mapping[str, Any], ctx: GateContext) -> list[str]:
    path = args.get("path")
    if isinstance(path, str):
        return [path]
    if tool in ("git_push", "open_pr"):
        return ctx.changed_files
    return []


def _files_changed(tool: str, args: Mapping[str, Any], ctx: GateContext) -> int:
    changed = set(ctx.changed_files)
    path = args.get("path")
    if tool in FILE_WRITE_TOOLS and isinstance(path, str):
        changed.add(path)  # count the change this call would make
    return len(changed)


# Tools that write one file. A rule (or Warden's own protection) naming `write_file` covers all
# of them, so policies written before `replace_in_file` existed (D-27) still apply to it.
FILE_WRITE_TOOLS = frozenset({"write_file", "replace_in_file"})


def _names_tool(rule: Rule, tool: str) -> bool:
    if "*" in rule.tools or tool in rule.tools:
        return True
    return tool in FILE_WRITE_TOOLS and "write_file" in rule.tools


def rule_matches(rule: Rule, tool: str, args: Mapping[str, Any], ctx: GateContext) -> bool:
    if not _names_tool(rule, tool):
        return False
    if rule.branches is not None:
        branch = args.get("branch")
        if not isinstance(branch, str) or not _any_glob(rule.branches, [branch]):
            return False
    if rule.paths is not None and not _any_glob(rule.paths, _target_paths(tool, args, ctx)):
        return False
    if rule.bump is not None and (ctx.bump is None or ctx.bump not in rule.bump):
        return False
    return not (
        rule.files_changed_over is not None
        and _files_changed(tool, args, ctx) <= rule.files_changed_over
    )


def evaluate(policy: Policy, tool: str, args: Mapping[str, Any], ctx: GateContext) -> Decision:
    if tool == FINISH:
        return Decision(outcome="allow", rule_id="builtin:finish", reason="ending the job")
    path = args.get("path")
    if tool in FILE_WRITE_TOOLS and isinstance(path, str) and path.startswith(PROTECTED_PREFIX):
        return Decision(
            outcome="deny",
            rule_id="builtin:protect-policy",
            reason="the agent may not change Warden's own policy files",
        )

    sections: list[tuple[Outcome, list[Rule]]] = [
        ("deny", policy.deny),
        ("ask", policy.ask),
        ("allow", policy.allow),
    ]
    for outcome, rules in sections:
        for rule in rules:
            if rule_matches(rule, tool, args, ctx):
                return Decision(
                    outcome=outcome, rule_id=rule.id, reason=rule.reason or f"{outcome} rule"
                )

    tool_def = TOOLS.get(tool)
    if tool_def is not None and not tool_def.side_effecting:
        return Decision(
            outcome="allow", rule_id="builtin:default-allow", reason="read-only or workspace tool"
        )
    return Decision(
        outcome="deny",
        rule_id="builtin:default-deny",
        reason=f"{tool} has side effects and no policy rule allows it",
    )
