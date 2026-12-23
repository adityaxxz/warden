"""D-51 (moved modules, edits that undo edits) and D-50 (run_progress), without a sandbox."""

import json
import re

from warden.agent.loop import run_progress
from warden.agent.revisits import EditHistory
from warden.tools.sandbox import failure_report, own_compile_errors
from warden.upgrade.guides import Guide, split_sections
from warden.upgrade.imports import (
    ImportFacts,
    ModuleFacts,
    guide_packages,
    import_spec,
    imported_names,
    package_of,
    parse_facts,
    path_tokens,
    render_companions,
    render_moved,
    requests_for,
)
from warden.upgrade.members import MemberHint, parse_hints, render_hints, wanted
from warden.upgrade.workorder import build_work_order

MISSING = (
    "TS2307 Cannot find module 'acme-sdk/version3/models/ticket' or its corresponding type "
    "declarations."
)
NO_MEMBER = "TS2305 Module '\"acme-sdk\"' has no exported member 'Version3Client'."
AS_VALUE = "TS2693 'BoardClient' only refers to a type, but is being used as a value here."

GUIDE = """# Moving to acme-sdk 4

## `version2` and `version3` became `cloud`

Import models from `acme-sdk/cloud`.

## The client

Create clients with a factory now.

## Express

The middleware moved out of this package: install `@acme-integrations/express5` for Express 5,
or `@acme-integrations/express4` for Express 4. `npm install @acme/extra@2 --save` as well.
"""

REPORT = f"""FAILED: the project does not compile
TypeScript errors: 4 in 3 files (tests did not run):
src/board.ts
  line 1: {MISSING}
  line 5: TS2693 'BoardClient' only refers to a type, but is being used as a value here.
src/api.ts
  line 1: TS2305 Module '"acme-sdk"' has no exported member 'Version3Client'.
src/server.ts
  line 1: TS2307 Cannot find module 'acme-sdk/express4' or its corresponding type declarations.
"""

FILES = {
    "src/board.ts": (
        "import {type Ticket} from 'acme-sdk/version3/models/ticket'\n"
        "import {BoardClient} from 'acme-sdk'\n"
        "\n"
        "export class Board {\n"
        "  client = new BoardClient({})\n"
        "}\n"
    ),
    "src/api.ts": "import {Version3Client} from 'acme-sdk'\n",
    "src/server.ts": "import {expressMiddleware} from 'acme-sdk/express4'\n",
}


class Code:
    def source_lines(self, refs: list[tuple[str, int]]) -> list[str]:
        out: list[str] = []
        for f, n in refs:
            lines = FILES.get(f, "").splitlines()
            out.append(lines[n - 1] if 0 < n <= len(lines) else "")
        return out

    def grep_code(self, pattern: str) -> list[str]:
        rx = re.compile(pattern)
        return [
            f"{f}:{n}:{ln}"
            for f, text in sorted(FILES.items())
            for n, ln in enumerate(text.splitlines(), 1)
            if rx.search(ln)
        ]


def facts_for(requests: list[tuple[str, list[str]]]) -> ImportFacts:
    """What the resolver reports for acme-sdk 4: models moved to /cloud, the client class became
    a type with a factory, Version3Client and the express middleware are gone."""
    entries = ["acme-sdk", "acme-sdk/cloud", "acme-sdk/core"]
    known = {
        "Ticket": (["acme-sdk/cloud"], False),
        "BoardClient": (["acme-sdk"], True),
    }
    related = {
        "BoardClient": {"createBoardClient": ["acme-sdk"]},
        "Ticket": {"TicketSchema": ["x"]},
    }
    modules = [
        ModuleFacts(
            spec=spec,
            package="acme-sdk",
            installed=True,
            version="4.0.0",
            entries=entries,
            found={n: known[n][0] for n in names if n in known},
            type_only=[n for n in names if n in known and known[n][1]],
            related={n: related[n] for n in names if n in related},
        )
        for spec, names in requests
    ]
    return ImportFacts({"acme-sdk": "^4.0.0", "express": "^5.1.0"}, modules)


def test_names_paths_and_tokens_of_missing_imports() -> None:
    assert package_of("@scope/pkg/sub/x") == "@scope/pkg"
    assert package_of("pkg/sub") == "pkg"
    assert package_of("./local") is None
    assert imported_names("import {type A, b as c, D} from 'x'") == ["A", "b", "D"]
    assert imported_names("import X from 'x'") == []
    assert import_spec("import {BoardClient} from 'acme-sdk'", "BoardClient") == "acme-sdk"
    assert import_spec("import {Other} from 'acme-sdk'", "BoardClient") is None
    # path segments beyond the package, without layout words; parts of a missing name
    assert path_tokens(MISSING) == {"version3", "ticket"}  # `models` is a layout word
    assert path_tokens(NO_MEMBER) == {"Version3"}  # `Client` is too common to point anywhere
    assert path_tokens("TS2307 Cannot find module 'acme-sdk/express4' or ...") == {"express4"}
    assert path_tokens("TS2339 Property 'x' does not exist") == set()


def test_requests_group_names_by_path_and_skip_relative_imports() -> None:
    requests = requests_for(
        [
            (MISSING, "import {type Ticket} from 'acme-sdk/version3/models/ticket'", None),
            (NO_MEMBER, "import {Version3Client} from 'acme-sdk'", None),
            (AS_VALUE, "  client = new BoardClient({})", "acme-sdk"),
            (AS_VALUE, "  client = new BoardClient({})", None),  # import not found: skipped
            ("TS2307 Cannot find module './local' or ...", "import {x} from './local'", None),
        ]
    )
    assert requests == [
        ("acme-sdk/version3/models/ticket", ["Ticket"]),
        ("acme-sdk", ["Version3Client", "BoardClient"]),
    ]


def test_moved_names_say_where_they_are_exported_now() -> None:
    requests = [
        ("acme-sdk/version3/models/ticket", ["Ticket"]),
        ("acme-sdk", ["Version3Client", "BoardClient"]),
    ]
    lines = render_moved(facts_for(requests), requests, frozenset({"BoardClient"}))
    text = "\n".join(lines)
    assert "   Ticket: import it from 'acme-sdk/cloud'" in text
    assert "TicketSchema" not in text  # related names only where they explain the error
    assert "Version3Client: no entry point of acme-sdk 4.0.0 exports it" in text
    assert "BoardClient: only a type now" in text
    assert "exports with BoardClient in their name: createBoardClient from 'acme-sdk'" in text
    # used only as a type, a type-only export is simply where to import it from
    plain = "\n".join(render_moved(facts_for(requests), requests))
    assert "only a type" not in plain


def test_companion_packages_are_listed_beside_the_projects_own_versions() -> None:
    sections = split_sections(GUIDE)
    assert guide_packages(sections) == [
        "@acme-integrations/express5",
        "@acme-integrations/express4",
        "@acme/extra",
    ]
    lines = render_companions(sections, facts_for([]), frozenset({"acme-sdk"}))
    assert lines[0] == (
        "- @acme-integrations/express5 (for express 5; this project has express ^5.1.0: matches)"
    )
    assert "express4 (for express 4; this project has express ^5.1.0: does not match)" in lines[1]
    assert lines[2] == "- @acme/extra"


def test_the_resolver_output_is_validated() -> None:
    facts = parse_facts(
        json.dumps(
            {
                "deps": {"a": "^1"},
                "modules": [{"spec": "a/b", "package": "a", "installed": False}],
            }
        )
    )
    assert facts.deps == {"a": "^1"}
    assert facts.modules[0].installed is False and facts.modules[0].found == {}


def test_work_order_states_moved_imports_and_matches_sections_by_path() -> None:
    guide = Guide("acme-sdk", "t", "u", "p", "0" * 64, tuple(split_sections(GUIDE)))
    asked: list[list[tuple[str, list[str]]]] = []

    def resolve(requests: list[tuple[str, list[str]]]) -> ImportFacts:
        asked.append(requests)
        return facts_for(requests)

    before = build_work_order([guide], REPORT, Code())
    order = build_work_order(
        [guide], REPORT, Code(), resolve=resolve, upgraded=frozenset({"acme-sdk"})
    )
    assert asked == [
        [
            ("acme-sdk/version3/models/ticket", ["Ticket"]),
            ("acme-sdk", ["BoardClient", "Version3Client"]),
            ("acme-sdk/express4", ["expressMiddleware"]),
        ]
    ]
    assert order.moved == 3 and before.moved == 0
    assert "Imports that no longer resolve" in order.text
    assert "Ticket: import it from 'acme-sdk/cloud'" in order.text
    assert "createBoardClient" in order.text
    # the express4 path points at the section naming the replacement packages, which are listed
    assert order.companions >= 2
    assert "@acme-integrations/express5 (for express 5" in order.text
    # path segments match sections: `version3` the heading of [1] (the ticket import and
    # Version3Client), `express4` the body of [3]; BoardClient is the resolver's to explain
    assert order.matched == 3
    assert order.text.count("guide: [1] `version2` and `version3` became `cloud`") == 2
    assert "guide: [3] Express" in order.text


def test_a_failing_resolver_leaves_the_work_order_as_before() -> None:
    guide = Guide("acme-sdk", "t", "u", "p", "0" * 64, tuple(split_sections(GUIDE)))

    def broken(requests: list[tuple[str, list[str]]]) -> ImportFacts:
        raise RuntimeError("sandbox gone")

    order = build_work_order([guide], REPORT, Code(), resolve=broken)
    assert order.moved == 0 and "Imports that no longer resolve" not in order.text
    assert order.errors == 4


def test_edits_that_bring_back_replaced_text_are_named() -> None:
    h = EditHistory()
    path = "src/board.ts"
    a, b = (
        "import {type Ticket} from 'acme-sdk/cloud'",
        "import {type Ticket} from 'acme-sdk/out/v3'",
    )
    assert (
        h.record("replace_in_file", {"path": path, "old_text": a, "new_text": b}, 9, (2, 9)) is None
    )
    note = h.record("replace_in_file", {"path": path, "old_text": b, "new_text": a}, 21, (2, 11))
    assert note is not None
    assert "your edit at step 9 replaced" in note
    assert "reported 9 compile errors" in note
    # the same text in another file is not a revisit; short texts never count
    assert (
        h.record("replace_in_file", {"path": "src/x.ts", "old_text": "q", "new_text": a}, 22, None)
        is None
    )
    assert (
        h.record("replace_in_file", {"path": path, "old_text": "x", "new_text": ")"}, 23, None)
        is None
    )
    # write_file: going back to a whole earlier version
    v1, v2 = "export const a = 1;\n", "export const a = 2;\n"
    assert h.record("write_file", {"path": "src/w.ts", "content": v1}, 30, None) is None
    assert h.record("write_file", {"path": "src/w.ts", "content": v2}, 31, (1, 3)) is None
    back = h.record("write_file", {"path": "src/w.ts", "content": v1}, 32, (1, 4))
    assert back is not None and "step 31" in back and "3 failing tests" in back


def test_run_progress_orders_compile_errors_before_failing_tests_before_a_pass() -> None:
    assert run_progress("PASSED\n3 passed") == (0, 0)
    assert run_progress("FAILED: ...\nTypeScript errors: 9 in 4 files (tests did not run):") == (
        2,
        9,
    )
    assert run_progress("FAILED (exit code 1)\n Tests  2 failed | 5 passed") == (1, 2)
    assert run_progress("FAILED (exit code 1)\n  4 failing") == (1, 4)
    assert run_progress("FAILED: installing dependencies failed") is None
    # fixing the last compile error is progress even if tests then fail
    tests_fail = run_progress("FAILED (exit code 1)  30 failed")
    one_error = run_progress("TypeScript errors: 1 in 1 files")
    assert tests_fail is not None and one_error is not None and tests_fail < one_error


def test_run_progress_counts_failing_tests_not_failing_files() -> None:
    """Practice runs, 2026-12-23: Jest and Vitest print the number of failing files first, so 4 and
    2 failing tests looked the same and partial progress earned nothing."""

    def jest(failed: int, passed: int) -> str:
        return (
            "FAILED (exit code 1)\nFAIL test/cli.e2e.test.ts (41.6 s)\n"
            "Test Suites: 1 failed, 3 passed, 4 total\n"
            f"Tests:       {failed} failed, 1 skipped, {passed} passed, 10 total\nTime: 42 s"
        )

    def vitest(failed: int) -> str:
        return (
            "FAILED (exit code 1)\n Test Files  1 failed | 3 passed (4)\n"
            f"      Tests  {failed} failed | {10 - failed} passed (10)\n"
        )

    assert run_progress(jest(4, 5)) == (1, 4) and run_progress(jest(2, 7)) == (1, 2)
    assert run_progress(vitest(4)) == (1, 4) and run_progress(vitest(2)) == (1, 2)
    assert run_progress("FAILED (exit code 1)\n# tests 9\n# pass 6\n# fail 3\n") == (1, 3)
    # a test file that cannot load hides its tests: worse than any failing test, better than a
    # compile error, and never "fewer failures"
    unloaded = (
        "Test suite failed to run\nTest Suites: 1 failed, 1 passed\nTests:  1 failed, 3 passed"
    )
    assert run_progress("FAILED (exit code 1)\n" + unloaded) == (2, 0)
    none_ran = "FAILED (exit code 1)\nTest Suites: 1 failed, 1 total\nTests:       0 total"
    assert run_progress(none_ran) == (2, 0)
    ranks = [(1, 30), (2, 0), (2, 1)]
    assert sorted(ranks) == ranks


def test_member_hints_render_closest_names_full_lists_and_lost_names() -> None:
    hints = [
        MemberHint(
            file="src/a.ts",
            line=3,
            code="TS2339",
            missing="del",
            kind="member",
            closest=["delete"],
            names=["delete", "get", "set"],
            total=3,
        ),
        MemberHint(
            file="src/a.ts",
            line=9,
            code="TS2353",
            missing="comment",
            kind="member",
            closest=[],
            names=[f"p{i}" for i in range(20)],
            total=20,
        ),
        MemberHint(
            file="src/b.ts",
            line=1,
            code="TS2304",
            missing="Version3Client",
            kind="name",
            closest=["CloudClient (pkg)", "createCloudClient (pkg)"],
            total=2,
        ),
    ]
    text = render_hints(hints)
    assert text.startswith("\n\nWarden: names the new types really have")
    assert "- src/a.ts:3 'del': closest names on that type: delete" in text
    assert "- src/a.ts:9 'comment': that type has: p0, p1" in text and "(20 in all)" in text
    assert "'Version3Client' no longer exists. Exports sharing a word: CloudClient (pkg)" in text
    assert render_hints([]) == ""


def test_member_hint_output_is_validated_and_only_wanted_for_known_errors() -> None:
    raw = '[{"file": "a.ts", "line": 1, "code": "TS2339", "missing": "x", "kind": "member"}]'
    (h,) = parse_hints(raw)
    assert h.closest == [] and h.total == 0
    assert parse_hints("") == []
    assert wanted("line 4: TS2339 Property 'del' does not exist")
    assert not wanted("line 4: TS2345 Argument of type 'A' is not assignable")


def test_run_progress_counts_tests_passing_with_only_a_lint_failure() -> None:
    # held-out martian run 1: 32 tests passed, `npm test` failed on its posttest lint
    lint_only = "FAILED (exit code 1)" + chr(10) + "Tests:       32 passed, 32 total"
    assert run_progress(lint_only) == (1, 0)
    assert run_progress("FAILED: installing dependencies failed") is None


def test_failure_report_reads_tsc_pretty_output_and_spots_the_projects_own_compile() -> None:
    pretty = "src/notion/blocks.ts:168:7 - error TS2322: Type 'A' is not assignable to type 'B'."
    plain = "src/a.ts(3,5): error TS2339: Property 'x' does not exist on type 'Y'."
    report = failure_report(chr(10).join([pretty, plain]))
    assert report.startswith("TypeScript errors: 2 in 2 files")
    assert "line 168: TS2322" in report and "line 3: TS2339" in report
    assert own_compile_errors("> pkg prepare" + chr(10) + pretty)
    assert not own_compile_errors("node_modules/dep/x.ts:1:1 - error TS1005: ';' expected.")
