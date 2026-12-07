"""Item-driven executor (D-37): Warden walks the work order group by group.

The free agent loop let a small model choose navigation, order, retries and "done", and live runs
lost a third of their steps to detours. Here Warden holds the checklist. Each group (the items one
guide section explains, or one file's items when no section matched) gets a short session: the
model sees only the current lines around its items, the guide's example and what was already tried,
and may use a handful of tools. Warden runs the tests after each edit and decides when a group's
errors are gone. What is left goes to the clean-up loop with a short summary.

This module is pure (no I/O): the agent loop calls it and runs the steps.
"""

from typing import Literal

from pydantic import BaseModel, Field

from warden.upgrade.workorder import parse_errors

GROUP_TURNS = 4  # model turns per group with compiler errors
CHECK_TURNS = 2  # a group of checks only: look, fix or say no_change (live run 14: 3 turns each)
CLEANUP_RESERVE = 12  # steps kept for the clean-up loop: tests, push, CI, PR, comment, finish
MAX_GROUPS = 12
EXCERPT_RADIUS = 5
REPORT_CHARS = 1_500
ITEM_TOOLS = frozenset({"replace_in_file", "read_file", "read_guide", "api_lookup", "resolve_item"})

Kind = Literal["error", "codemod", "check"]
Status = Literal["resolved", "no_change", "unresolved", "skipped"]

INSTRUCTIONS = """You are fixing one group of related items in a dependency major-version \
upgrade. Warden walks you through the work order one group at a time and runs the tests after \
each edit.
- Edit with replace_in_file. Copy old_text exactly from the current lines shown (the line numbers \
are not part of the text). You may make several edits in one reply.
- Follow the guide example given with the group. read_guide(n) gives the full section; api_lookup \
shows the new version's type definitions.
- When every item in the group is fixed, call resolve_item with status "done". If an item is \
already correct (for example the codemod got it right), call resolve_item with "no_change" and say \
why. If you cannot fix it, call resolve_item with "give_up" and say what blocks you.
- Never silence a type error with a type argument, a cast, any or @ts-ignore; fix the cause."""


class GroupItem(BaseModel):
    file: str
    line: int
    kind: Kind
    code: str
    error: str = ""
    before: str = ""  # codemod items: the line before the codemod rewrote it


class Group(BaseModel):
    key: str  # "s12" for a guide section, "f:src/x.ts" for a file with no matched section
    title: str
    sections: list[int] = Field(default_factory=list[int])
    items: list[GroupItem] = Field(default_factory=list[GroupItem])
    notes: list[str] = Field(default_factory=list[str])  # guide examples and gists, rendered

    @property
    def error_files(self) -> set[str]:
        return {i.file for i in self.items if i.kind == "error"}

    @property
    def only_errors(self) -> bool:
        return all(i.kind == "error" for i in self.items)


class GroupOutcome(BaseModel):
    key: str
    title: str
    status: Status
    turns: int = 0
    reason: str = ""
    tried: list[str] = Field(default_factory=list[str])


def excerpt(text: str, anchors: list[tuple[str, int]], radius: int = EXCERPT_RADIUS) -> str:
    """Numbered lines around each anchor (code, original line). The code is looked up in the
    current text first, so earlier edits that shifted lines do not matter; the original line
    number is the fallback. Overlapping windows are merged."""
    lines = text.splitlines()
    centers: list[int] = []
    for code, line in anchors:
        wanted = code.strip()
        hits = [n for n, ln in enumerate(lines, 1) if wanted and ln.strip() == wanted]
        if hits:
            centers.append(min(hits, key=lambda n: abs(n - line)))
        elif 0 < line <= len(lines):
            centers.append(line)
    if not centers:
        return "\n".join(f"{n:>4}  {ln}" for n, ln in enumerate(lines[: 2 * radius + 1], 1))
    spans: list[tuple[int, int]] = []
    for c in sorted(set(centers)):
        lo, hi = max(1, c - radius), min(len(lines), c + radius)
        if spans and lo <= spans[-1][1] + 1:
            spans[-1] = (spans[-1][0], max(spans[-1][1], hi))
        else:
            spans.append((lo, hi))
    out: list[str] = []
    for lo, hi in spans:
        if out:
            out.append("   ...")
        out.extend(f"{n:>4}  {lines[n - 1]}" for n in range(lo, hi + 1))
    return "\n".join(out)


def group_prompt(group: Group, view: str, tried: list[str]) -> str:
    """The user message of one group's session."""
    out = [f"Group: {group.title}", "", "Items:"]
    for k, i in enumerate(group.items, 1):
        if i.kind == "error":
            out.append(f"{k}. {i.file}:{i.line} error {i.error[:220]}")
        elif i.kind == "codemod":
            out.append(
                f"{k}. {i.file}:{i.line} the codemod rewrote `{i.before[:140]}` as "
                f"`{i.code[:140]}`: check it keeps the old behaviour"
            )
        else:
            out.append(
                f"{k}. {i.file}:{i.line} uses an API the guide says changed: `{i.code[:160]}`"
            )
    if group.notes:
        out += ["", "From the official migration guide:", *group.notes]
    out += ["", "Current lines (line numbers are not part of the text):", view]
    if tried:
        out += ["", "Already tried in this group (do not repeat):", *(f"- {t}" for t in tried)]
    return "\n".join(out)


def baseline_errors(groups: list[Group]) -> set[tuple[str, str]]:
    """(file, message) of every error in the work order, whichever group owns it."""
    return {(i.file, i.error) for g in groups for i in g.items if i.kind == "error"}


def remaining_errors(group: Group, report: str, baseline: set[tuple[str, str]]) -> list[str]:
    """The group's own errors still reported, plus errors in its files that were not there before
    (the edit broke something). Another group's error in the same file does not count: live run 13
    kept the `.errors` group open for 4 turns because `invalid_string` sat in the same file."""
    own = {(i.file, i.error) for i in group.items if i.kind == "error"}
    return [
        f"{f}:{n} {msg}"
        for f, n, msg in parse_errors(report)
        if f in group.error_files and ((f, msg) in own or (f, msg) not in baseline)
    ]


def turn_limit(group: Group) -> int:
    return GROUP_TURNS if group.error_files else CHECK_TURNS


def by_value(groups: list[Group]) -> list[Group]:
    """Errors first, then the codemod's rewrites, then checks; within checks, those with a guide
    example matching their code before those with only a sentence (req.body, app.listen: live run
    14 spent its budget on those and never reached the route syntax)."""

    def rank(g: Group) -> int:
        kinds = {i.kind for i in g.items}
        if "error" in kinds:
            return 0
        if "codemod" in kinds:
            return 1
        return 2 if any(n.endswith(" example:") for n in g.notes) else 3

    return sorted(groups, key=rank)  # stable: work order order within a rank


def initial_errors(group: Group) -> list[str]:  # before any check has run
    return [f"{i.file}:{i.line} {i.error}" for i in group.items if i.kind == "error"]


def check_note(report: str, left: list[str]) -> str:
    text = report if len(report) <= REPORT_CHARS else report[:REPORT_CHARS] + "\n[... cut]"
    verdict = (
        "This group's errors remain:\n" + "\n".join(f"- {e[:200]}" for e in left)
        if left
        else "No compiler errors remain in this group's files."
    )
    return f"Warden ran the tests after your edit:\n{text}\n\n{verdict}"


def outcome_summary(outcomes: list[GroupOutcome], groups: list[Group]) -> str:
    """What the clean-up loop is told about the item phase."""
    if not outcomes:
        return ""
    by_key = {g.key: g for g in groups}
    done = [o for o in outcomes if o.status in ("resolved", "no_change")]
    out = [
        "",
        f"Item phase: Warden walked the work order group by group; {len(done)} of "
        f"{len(outcomes)} groups resolved.",
    ]
    rest = [o for o in outcomes if o.status not in ("resolved", "no_change")]
    if rest:
        out.append("Not resolved (finish these first, then run_tests):")
        for o in rest:
            out.append(f"- {o.title} ({o.status}{': ' + o.reason if o.reason else ''})")
            for i in by_key[o.key].items if o.key in by_key else []:
                out.append(f"    {i.file}:{i.line} {i.error or i.code}"[:220])
            out.extend(f"    tried: {t}"[:220] for t in o.tried[-3:])
    else:
        out.append("Run run_tests: if it passes, push; otherwise fix what still fails.")
    return "\n".join(out)


def items_line(outcomes: list[GroupOutcome]) -> str:
    """For the PR body and the audit log: "9 of 12 work-order groups resolved"."""
    if not outcomes:
        return ""
    done = sum(1 for o in outcomes if o.status in ("resolved", "no_change"))
    return f"{done} of {len(outcomes)} work-order groups resolved item by item"


def unresolved_flagged(
    flagged: list[tuple[str, str]], groups: list[Group], outcomes: list[GroupOutcome]
) -> list[tuple[str, str]]:
    """Flagged lines that still need the push hold: those outside every resolved group."""
    resolved = {o.key for o in outcomes if o.status in ("resolved", "no_change")}
    seen = {(i.file, i.code.strip()) for g in groups if g.key in resolved for i in g.items}
    return [(f, c) for f, c in flagged if (f, c.strip()) not in seen]
