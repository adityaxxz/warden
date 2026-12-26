"""D-62: what Warden keeps of a job's attempts, and how it reads one error out of a test report.
The reports are shortened copies of real ones from the runs of 2026-12-24."""

from warden.agent.stuck import (
    Attempts,
    Lookups,
    first_error,
    step_back_note,
    step_back_request,
)

JEST_PARSE = """FAILED (exit code 1)
> jest
FAIL tests/index.test.ts
  \u25cf Test suite failed to run
    Jest encountered an unexpected token
    Jest failed to parse a file. This happens e.g. when your code uses non-standard syntax.
    Details:
    /home/user/repo/node_modules/@actions/core/lib/core.js:10
    import { issue, issueCommand } from './command.js';
    ^^^^^^
    SyntaxError: Cannot use import statement outside a module
      at Object.require (src/index.ts:1:1)
Test Suites: 1 failed, 1 total
"""


def _jest_missing(module: str, by: str) -> str:
    return (
        "FAILED (exit code 1)\nFAIL tests/index.test.ts\n  \u25cf Test suite failed to run\n"
        f"    Cannot find module '{module}' from '{by}'\n    Require stack:\n      src/index.ts\n"
        "Test Suites: 1 failed, 1 total\n"
    )


CORE = _jest_missing("@actions/core", "src/index.ts")
HTTP = _jest_missing("@actions/http-client", "node_modules/@actions/core/lib/oidc-utils.js")


def test_the_first_error_is_the_specific_one() -> None:
    # not Jest's opening advice, which is the same for every package
    assert first_error(JEST_PARSE) == (
        "node_modules/@actions/core/lib/core.js:10: "
        "SyntaxError: Cannot use import statement outside a module"
    )
    assert first_error(CORE) == "Cannot find module '@actions/core' from 'src/index.ts'"
    vitest = (
        "FAILED (exit code 1)\n FAIL  test/routes.test.ts > orders > [E5] numeric order IDs only\n"
        "TypeError: Unexpected ( at index 11: /orders/:id(\\d+)\n \u276f consumeUntil x.ts:245:15\n"
    )
    assert first_error(vitest) == "TypeError: Unexpected ( at index 11: /orders/:id(\\d+)"
    config = (
        "FAIL tests/index.test.ts\n  \u25cf Test suite failed to run\n    Configuration error:\n"
        "    Could not locate module @actions/core mapped as:\n"
    )
    assert first_error(config).startswith("Configuration error: Could not locate module")
    assert first_error("FAILED (exit code 1)\n Tests  2 failed | 0 passed") == ""


def test_a_test_runner_that_refuses_to_start_is_named_by_its_header() -> None:
    report = (
        "FAILED (exit code 1)\n> jest\n\u25cf Multiple configurations found:\n"
        "    * /home/user/repo/jest.config.js\n    * /home/user/repo/jest.config.mjs\n"
        "  Implicit config resolution does not allow multiple configuration files.\n"
    )
    assert first_error(report) == (
        "\u25cf Multiple configurations found: * jest.config.js * jest.config.mjs Implicit config "
        "resolution does not allow multiple configuration files."
    )
    a = Attempts()
    a.crashed(1, report)
    assert a.flat == 0  # nothing to be stuck at yet
    a.tested(2, "TypeError: x", (1, 2), None)
    a.crashed(3, report)
    a.crashed(4, report)
    assert a.flat == 2 and a.best_step == 2
    assert "- step 4: the test command itself failed: \u25cf Multiple" in a.errors()


def test_a_compile_error_is_given_by_its_reason() -> None:
    report = (
        "FAILED (exit code 1)\nTypeScript errors: 1 in 1 files (tests did not run):\n"
        "src/blocks.ts\n  line 168: TS2322 Type 'A[]' is not assignable to type 'B[]'.\n"
    )
    assert first_error(report) == "TS2322 Type 'A[]' is not assignable to type 'B[]'."
    with_reason = report + "    because: Property 'table_row' is missing in type 'A'.\n"
    assert first_error(with_reason) == "Property 'table_row' is missing in type 'A'."


def test_a_new_load_error_and_a_return_to_an_old_one_are_named() -> None:
    a = Attempts()
    assert a.tested(9, CORE, (2, 0), None) == ""  # nothing to compare with
    assert a.tested(14, CORE, (2, 0), (2, 0)) == ""  # the same error again
    further = a.tested(45, HTTP, (2, 0), (2, 0))
    assert "with a new error" in further and "@actions/http-client" in further
    assert "keep the edit" in further
    back = a.tested(47, CORE, (2, 0), (2, 0))
    assert "the error of step 9 again" in back and "@actions/http-client" in back
    # failing tests and compile errors are counted, so they need no such note
    b = Attempts()
    b.tested(1, "TypeError: a is not a function", (1, 2), None)
    assert b.tested(2, "TypeError: b is not a function", (1, 2), (1, 2)) == ""


def test_attempts_since_the_best_result_with_their_edits() -> None:
    a = Attempts()
    a.tested(1, "TypeError: old", (1, 3), None)
    a.edit("replace_in_file", {"path": "src/a.ts", "old_text": "x\none", "new_text": "x\ntwo"})
    a.tested(3, "TypeError: best", (1, 1), (1, 3))
    assert a.flat == 0 and a.best_step == 3
    a.edit("write_file", {"path": "package.json", "content": '{\n"a": 1\n}'})
    a.tested(5, "TypeError: five", (1, 1), (1, 1))
    a.edit("write_file", {"path": "package.json", "content": '{\n"a": 2\n}'})
    a.tested(7, "TypeError: seven", (1, 2), (1, 1))
    assert a.flat == 2 and a.best_step == 3

    text = a.text()
    assert "TypeError: old" not in text  # before the best result
    assert "[step 3] 1 failing test: TypeError: best\nafter these edits:\nsrc/a.ts\n-one\n+two" in (
        text
    )
    assert "package.json\nwrote the whole file" in text
    assert 'package.json\n-"a": 1\n+"a": 2' in text  # only what changed since the last write
    assert a.errors().splitlines()[-1] == "- step 7: 2 failing tests: TypeError: seven"

    a.undone()
    a.tested(9, "TypeError: nine", (1, 1), (1, 1))
    assert "Warden put the best files back" in a.text()


def test_a_long_list_keeps_the_best_and_the_latest_attempts() -> None:
    a = Attempts()
    a.tested(1, "TypeError: best", (1, 1), None)
    for n in range(2, 60):
        a.edit("replace_in_file", {"path": "a.ts", "old_text": "x" * 300, "new_text": "y" * 300})
        a.tested(n, f"TypeError: number {n}", (1, 1), (1, 1))
    text = a.text()
    assert len(text) < 8_000
    assert text.startswith("[step 1]") and "attempts left out]" in text and "[step 59]" in text


def test_the_request_carries_no_history_and_the_note_works_without_a_review() -> None:
    request = step_back_request(
        "Upgrade x",
        ["Never edit tests"],
        "[step 3] ...",
        {"src/a.ts": "A", "package-lock.json": "L"},
        "the report",
        500,
    )
    assert request.tools == [] and len(request.messages) == 2
    body = request.messages[1].content
    assert "Never edit tests" in body and "--- src/a.ts\nA" in body and "the report" in body
    assert "package-lock.json" not in body

    note = step_back_note(3, 7, "- step 9: 1 failing test", "Use an array of paths.")
    assert "nothing better than step 7" in note and "Use an array of paths." in note
    assert "approach of a different kind" in step_back_note(3, 7, "- step 9", "")


def test_lookups_go_into_the_request_guide_first() -> None:
    seen = Lookups()
    seen.add("read_guide", {"section": 23}, "Regexp characters are not supported.")
    seen.add("api_lookup", {"name": "Old"}, "Old: 1")
    seen.add("api_lookup", {"name": "New"}, "New: 1")
    seen.add("read_file", {"path": "src/a.ts"}, "never kept: the changed files are shown")
    text = seen.text(9_000)
    order = [text.index(x) for x in ("read_guide(23)", "api_lookup(New)", "api_lookup(Old)")]
    assert order == sorted(order) and "read_file" not in text

    seen.add("api_lookup", {"name": "Old"}, "Old: 2")  # asked again: the newest now
    text = seen.text(9_000)
    assert text.index("Old: 2") < text.index("New: 1") and "Old: 1" not in text
    seen.add("api_lookup", {"name": "Big"}, "x" * 5_000)
    short = seen.text(120)  # what does not fit is left out whole
    assert "Regexp characters" in short and "xxx" not in short
    assert seen.text(0) == ""

    request = step_back_request("t", [], "a", {}, "r", 500, lookups=text)
    assert "What the agent looked up:\n--- read_guide(23)" in request.messages[1].content
