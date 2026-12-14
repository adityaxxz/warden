"""D-27 pieces that need no sandbox: codemod allowlist, git status parsing, compact test output, and
the policy treating replace_in_file like write_file."""

from warden.policy import GateContext, evaluate
from warden.policy.models import Policy, Rule
from warden.tools.sandbox import _porcelain_paths, failure_report  # pyright: ignore[reportPrivateUsage]
from warden.upgrade.codemods import codemod_for

TSC_OUTPUT = """
> warden-demo-zod@1.0.0 test
> tsc --noEmit && vitest run test

src/config.ts(5,64): error TS2769: No overload matches this call.
src/errors.ts(22,30): error TS2339: Property 'errors' does not exist on type 'ZodError<unknown>'.
src/config.ts(6,66): error TS2769: No overload matches this call.
"""

VITEST_OUTPUT = """
 \x1b[32m✓\x1b[39m items > [E1] list
 ✓ items > [E1] create
 \u00d7 orders > [E5] numeric ids only
   AssertionError: expected 404 to be 200
 Tests  1 failed | 2 passed (3)
"""


def test_codemods_are_chosen_by_package_and_major_versions() -> None:
    zod = codemod_for("zod 3.25.76 -> 4.6.7")
    assert zod is not None and zod.command[2] == "zod-v3-to-v4@1.22.5"
    express = codemod_for("express 4.22.3 -> 5.3.0; @types/express 4.17.25 -> 5.0.6")
    assert express is not None and "codemod@1.18.7" in express.command
    assert codemod_for("zod 4.0.0 -> 5.0.0") is None  # no codemod for that step
    assert codemod_for("lru-cache 6.0.0 -> 11.5.4") is None
    assert codemod_for("") is None


def test_git_status_paths_with_untracked_renames_and_node_modules() -> None:
    status = (
        " M src/a.ts\n?? src/new.ts\nR  src/old.ts -> src/moved.ts\n"
        " M node_modules/x/y.js\nM  test/a.test.ts\n"
    )
    assert _porcelain_paths(status) == {
        "src/a.ts": False,
        "src/new.ts": True,
        "src/moved.ts": False,
        "test/a.test.ts": False,
    }


def test_typescript_errors_are_grouped_by_file() -> None:
    report = failure_report(TSC_OUTPUT)
    assert report.splitlines() == [
        "TypeScript errors: 3 in 2 files (tests did not run):",
        "src/config.ts",
        "  line 5: TS2769 No overload matches this call.",
        "  line 6: TS2769 No overload matches this call.",
        "src/errors.ts",
        "  line 22: TS2339 Property 'errors' does not exist on type 'ZodError<unknown>'.",
    ]


def test_long_typescript_reports_are_cut_at_a_line() -> None:
    many = "\n".join(f"src/f{i}.ts(1,1): error TS1000: {'x' * 150}" for i in range(80))
    report = failure_report(many, limit=1_000)
    assert len(report) < 1_100 and report.endswith("[... more errors cut]")


def test_vitest_failures_keep_only_the_failing_lines() -> None:
    report = failure_report(VITEST_OUTPUT)
    assert "[E1]" not in report and "\x1b" not in report
    assert "[E5] numeric ids only" in report and "expected 404 to be 200" in report


POLICY = Policy(
    deny=[
        Rule(id="no-test-edits", tools=["write_file", "git_push"], paths=["test/**"]),
    ],
    allow=[],
)


def test_replace_in_file_is_covered_by_write_file_rules_and_policy_protection() -> None:
    ctx = GateContext()
    test_edit = evaluate(POLICY, "replace_in_file", {"path": "test/a.test.ts"}, ctx)
    assert (test_edit.outcome, test_edit.rule_id) == ("deny", "no-test-edits")
    src_edit = evaluate(POLICY, "replace_in_file", {"path": "src/a.ts"}, ctx)
    assert src_edit.outcome == "allow"
    policy_edit = evaluate(POLICY, "replace_in_file", {"path": ".warden/policy.yaml"}, ctx)
    assert (policy_edit.outcome, policy_edit.rule_id) == ("deny", "builtin:protect-policy")


def test_the_silencing_report_counts_what_a_whole_fix_hides() -> None:
    from warden.tools.edit_checks import silencing_report

    old = "const a = f(x);\nconst b = g(y);\nconst c = h(z);\nreturn a;\n"
    new = (
        "// @ts-ignore\nconst a = f(x);\n"  # a suppression
        "const b = g(y) as any;\n"  # another suppression
        "const c = h<Foo>(z);\n"  # a type argument only
        "return a.issues;\n"  # a real change: not counted
    )
    assert sorted(silencing_report(old, new)) == sorted(
        ["@ts-ignore", "as any", "type argument only"]
    )
    assert silencing_report(old, old) == []
    assert silencing_report("// @ts-ignore\nx\n", "// @ts-ignore\ny\n") == []  # already there
    assert silencing_report("", "const v = w as Bar;\n") == []  # a new file's casts are not edits
