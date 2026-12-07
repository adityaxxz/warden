"""D-37: the item-driven executor's pure parts (groups, excerpts, prompts, outcomes)."""

from warden.upgrade.executor import (
    Group,
    GroupItem,
    GroupOutcome,
    Kind,
    baseline_errors,
    by_value,
    check_note,
    excerpt,
    group_prompt,
    initial_errors,
    items_line,
    outcome_summary,
    remaining_errors,
    turn_limit,
    unresolved_flagged,
)

FILE = "\n".join(f"line {n}" for n in range(1, 31)) + "\n"

ROUTES = Group(
    key="s23",
    title="[23] Changed > Path route matching syntax",
    sections=[23, 32],
    items=[
        GroupItem(
            file="src/archive.ts",
            line=5,
            kind="error",
            code='res.json({ month: req.params.month ?? "latest" });',
            error="TS2551 Property 'month' does not exist",
        ),
        GroupItem(file="src/files.ts", line=4, kind="check", code='app.get("/files/*", h);'),
    ],
    notes=["[23] example:", "  -app.get('/:file.:ext?', h)", "  +app.get('/:file{.:ext}', h)"],
)


def test_excerpt_finds_the_code_where_it_moved_and_merges_windows() -> None:
    text = FILE.replace("line 12", "const x = 1;")
    # the item said line 10, an earlier edit moved it to 12: the code wins over the number
    out = excerpt(text, [("const x = 1;", 10)], radius=1)
    assert out.splitlines() == ["  11  line 11", "  12  const x = 1;", "  13  line 13"]
    merged = excerpt(FILE, [("line 5", 5), ("line 7", 7), ("line 20", 20)], radius=1)
    assert merged.splitlines() == [
        "   4  line 4",
        "   5  line 5",
        "   6  line 6",
        "   7  line 7",
        "   8  line 8",
        "   ...",
        "  19  line 19",
        "  20  line 20",
        "  21  line 21",
    ]
    assert excerpt(FILE, [("gone", 99)], radius=1).startswith("   1  line 1")  # fallback: top


def test_group_prompt_lists_items_guide_lines_and_what_was_tried() -> None:
    text = group_prompt(ROUTES, "--- src/archive.ts\n   5  res.json(...)", ["turn 1: edited x"])
    assert text.startswith("Group: [23] Changed > Path route matching syntax")
    assert "1. src/archive.ts:5 error TS2551 Property 'month' does not exist" in text
    assert '2. src/files.ts:4 uses an API the guide says changed: `app.get("/files/*", h);`' in text
    assert "From the official migration guide:\n[23] example:" in text
    assert "Current lines (line numbers are not part of the text):\n--- src/archive.ts" in text
    assert "Already tried in this group (do not repeat):\n- turn 1: edited x" in text
    rewrite = Group(
        key="s3",
        title="[3] drops invalid_type_error",
        items=[
            GroupItem(
                file="src/p.ts",
                line=2,
                kind="codemod",
                code="age: z.int(),",
                before='age: z.number({ invalid_type_error: "x" }),',
            )
        ],
    )
    assert (
        'the codemod rewrote `age: z.number({ invalid_type_error: "x" }),` as `age: z.int(),`'
        in (group_prompt(rewrite, "", []))
    )


def test_errors_are_counted_only_in_the_groups_error_files() -> None:
    report = (
        "FAILED (exit code 2)\nTypeScript errors: 2 in 2 files (tests did not run):\n"
        "src/archive.ts\n  line 5: TS2551 Property 'month' does not exist\n"
        "src/other.ts\n  line 1: TS2304 Cannot find name 'x'.\n"
    )
    base = baseline_errors([ROUTES])
    assert remaining_errors(ROUTES, report, base) == [
        "src/archive.ts:5 TS2551 Property 'month' does not exist"
    ]
    assert remaining_errors(ROUTES, "PASSED\nTests 3 passed", base) == []
    # live run 13: another group's error in the same file must not keep this group open
    shared = report.replace(
        "src/archive.ts\n  line 5: TS2551 Property 'month' does not exist\n",
        "src/archive.ts\n  line 9: TS2678 Type '\"invalid_string\"' is not comparable\n",
    )
    other_group = base | {("src/archive.ts", "TS2678 Type '\"invalid_string\"' is not comparable")}
    assert remaining_errors(ROUTES, shared, other_group) == []
    # but an error the edit introduced in this group's file does count
    assert remaining_errors(ROUTES, shared, base) == [
        "src/archive.ts:9 TS2678 Type '\"invalid_string\"' is not comparable"
    ]
    assert initial_errors(ROUTES) == ["src/archive.ts:5 TS2551 Property 'month' does not exist"]
    assert ROUTES.error_files == {"src/archive.ts"} and not ROUTES.only_errors
    assert "No compiler errors remain" in check_note("PASSED", [])
    assert "This group's errors remain:\n- src/archive.ts:5" in check_note(
        report, ["src/archive.ts:5 x"]
    )
    assert check_note("x" * 3_000, []).count("x") == 1_500  # long reports are cut


def test_outcome_summary_names_what_is_left_and_the_pr_line_counts_groups() -> None:
    outcomes = [
        GroupOutcome(
            key="s23",
            title=ROUTES.title,
            status="unresolved",
            reason="turn limit",
            tried=["turn 1: edited src/archive.ts; still failing: x"],
        ),
        GroupOutcome(key="s4", title="[4] app.del()", status="no_change", reason="codemod right"),
        GroupOutcome(key="s6", title="[6] Pluralized", status="skipped", reason="budget"),
    ]
    groups = [ROUTES]
    text = outcome_summary(outcomes, groups)
    assert "1 of 3 groups resolved" in text
    assert "- [23] Changed > Path route matching syntax (unresolved: turn limit)" in text
    assert '    src/files.ts:4 app.get("/files/*", h);' in text
    assert "    tried: turn 1: edited src/archive.ts" in text
    assert "- [6] Pluralized (skipped: budget)" in text
    assert items_line(outcomes) == "1 of 3 work-order groups resolved item by item"
    assert outcome_summary([], []) == "" and items_line([]) == ""
    everything = [GroupOutcome(key="s4", title="t", status="resolved")]
    assert "Run run_tests: if it passes, push" in outcome_summary(everything, [])


def test_only_lines_of_unresolved_groups_hold_the_push() -> None:
    flagged = [("src/files.ts", 'app.get("/files/*", h);'), ("src/p.ts", "age: z.int(),")]
    resolved = [GroupOutcome(key="s23", title="t", status="resolved")]
    assert unresolved_flagged(flagged, [ROUTES], resolved) == [("src/p.ts", "age: z.int(),")]
    open_ = [GroupOutcome(key="s23", title="t", status="unresolved")]
    assert unresolved_flagged(flagged, [ROUTES], open_) == flagged


def test_groups_no_guide_section_explains_get_an_automatic_api_lookup() -> None:
    from typing import Any

    from pydantic import BaseModel

    from warden.tools.base import ToolResult
    from warden.upgrade.workflow import lookup_unmatched

    class Backend:
        def __init__(self) -> None:
            self.asked: list[str] = []

        def execute(self, name: str, args: BaseModel, idempotency_key: str | None) -> ToolResult:
            symbol = str(args.model_dump()["name"])
            self.asked.append(symbol)
            if symbol == "ZodError":
                return ToolResult(
                    ok=True, output="Declarations of ZodError ...\n  issues: Issue[];"
                )
            return ToolResult(ok=True, output=f"no declaration of {symbol}")

        def policy_text(self) -> str | None:
            return None

        def changed_files(self) -> list[str]:
            return []

        def close(self) -> None:
            return None

    groups: list[dict[str, Any]] = [
        {
            "key": "f:src/errors.ts",
            "items": [
                {"error": "TS2339 Property 'errors' does not exist on type 'ZodError<unknown>'."},
                {"error": "TS2678 Type '\"invalid_string\"' is not comparable to type 'Thing'."},
            ],
        },
        {"key": "s12", "items": [{"error": "TS2339 on type 'Other<x>'."}]},
    ]
    backend = Backend()
    lookup_unmatched(groups, backend)
    assert backend.asked == ["Thing", "ZodError"]  # only the unmatched group, type names only
    notes = [str(n) for n in groups[0]["notes"]]
    assert len(notes) == 1  # Thing had no declaration
    assert notes[0].startswith("api_lookup(ZodError), run by Warden:\nDeclarations of ZodError")
    assert "notes" not in groups[1]


def test_upgrade_jobs_use_the_eval_dev_pool_on_gemini_alone() -> None:
    """D-38: the demo pool held two runs a day; one model per run keeps scores comparable."""
    from warden.db.models import UpgradeJob
    from warden.upgrade.workflow import build_task

    row = UpgradeJob(
        job_id="j",
        repo="o/r",
        installation_id=1,
        pr_number=2,
        head_sha="a" * 40,
        head_ref="renovate/major-zod",
        base_branch="main",
        title="update zod to v4",
        bump="major",
        packages="zod 3.25.76 -> 4.6.7",
    )
    task = build_task(row, "zod-v4")
    assert (task.purpose, task.llm_policy, task.pinned) == ("dev", "pinned_model", "gemini")


def test_check_groups_get_fewer_turns_and_groups_run_in_order_of_value() -> None:
    def g(key: str, kinds: list[Kind], notes: list[str] | None = None) -> Group:
        items = [
            GroupItem(
                file=f"src/{key}.ts",
                line=1,
                kind=k,
                code="x",
                error="TS1 e" if k == "error" else "",
            )
            for k in kinds
        ]
        return Group(key=key, title=key, items=items, notes=notes or [])

    sentence = g("body", ["check"], ["[30] req.body is undefined now."])
    example = g("routes", ["check"], ["[23] example:", "  -app.get('/*')"])
    rewrite = g("del", ["codemod"])
    error = g("params", ["error", "check"])
    ordered = by_value([sentence, example, rewrite, error])
    assert [x.key for x in ordered] == ["params", "del", "routes", "body"]
    assert (turn_limit(error), turn_limit(rewrite), turn_limit(example)) == (4, 2, 2)
