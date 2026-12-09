"""Behaviour snapshot logic (D-40): guarding a probe, filtering library noise, the brief."""

import json

from warden.upgrade.snapshot import (
    BUNDLE_CHARS,
    PROBE_FAILED,
    PROBE_OWN,
    Change,
    behaviour_note,
    bundle,
    check_text,
    compare,
    extract_code,
    guard,
    probe_request,
    rank,
    signature,
    source_literals,
    summary,
)

PROBE = """import request from "supertest";
import { record } from "./record.mts";
import { createApp, allRoutes } from "../src/app";
import * as orders from "../src/routes/orders";
import config from "../src/config";

export async function probe(): Promise<void> {
  const app = createApp(allRoutes);
  const helper = (r: any) => ({ status: r.status });
  const parsed = await load("x");
  await record("a", () => request(app).get("/a"));
}
"""


def test_guard_turns_app_imports_into_guarded_loads_and_setup_into_lazy_values() -> None:
    out = guard(PROBE)
    assert out is not None
    assert out.startswith('import { lazy, load } from "./record.mts";\n')
    assert 'const { createApp, allRoutes } = (await load("../src/app"));' in out
    assert 'const orders = (await load("../src/routes/orders"));' in out
    assert 'const config = (await load("../src/config")).default;' in out
    assert 'import request from "supertest";' in out  # only app code is guarded
    assert "  const app = lazy(() => createApp(allRoutes));" in out
    assert "  const helper = (r: any) => ({ status: r.status });" in out  # functions stay
    assert '  const parsed = await load("x");' in out  # awaited values stay eager
    assert guard("export function other() {}\n") is None


def test_extract_code_takes_the_fenced_block() -> None:
    assert extract_code("Here:\n```ts\nconst x = 1;\n```\nDone") == "const x = 1;\n"
    assert extract_code("const y = 2;") == "const y = 2;\n"


def test_bundle_puts_files_using_the_package_first_and_stays_in_budget() -> None:
    files = {
        "package.json": '{"name": "app"}',
        "src/a.ts": "export const a = 1;\n",
        "src/z.ts": 'import { z } from "zod";\nexport const S = z.string();\n',
        "src/big.ts": "x" * BUNDLE_CHARS,
    }
    text = bundle(files, ["zod"])
    assert text.index("--- src/z.ts") < text.index("--- src/a.ts")
    assert text.startswith('--- package.json\n{"name": "app"}')
    assert "src/big.ts" not in text and "[1 more source files left out for length]" in text
    req = probe_request(text)
    assert "export\n`async function probe(): Promise<void>`" in str(req.messages[1].content)


SRC = {
    "src/profile.ts": 'z.number({ invalid_type_error: "Age must be a number" });\n'
    'const short = "ok";\n',
    "src/search.ts": 'const catalog = ["red shirt", "blue hat"];\n',
}


def test_library_wording_is_ignored_and_the_apps_own_message_counts() -> None:
    lits = source_literals(SRC)
    assert lits == {"Age must be a number", "red shirt", "blue hat"}  # sentences only

    def err(msg: str, **extra: object) -> dict[str, object]:
        return {"success": False, "error": {"name": "ZodError", "message": msg, **extra}}

    old = {
        # zod 4 rewords a default message and drops enumerable fields: same meaning
        "default": err('[{"message": "Number must be greater than or equal to 0"}]', issues=[]),
        # the app's own message disappears: Z2, a real break
        "custom": err('[{"message": "Age must be a number"}]'),
        # returned before, throws now: a real break
        "throws": {"max": "<Infinity>", "min": 0},
        # a route's data changes: a real break (E8)
        "route": {"status": 200, "body": [{"id": 2}], "text": "[...]"},
        # the two old runs disagree: dropped
        "flaky": 1,
        "same": {"status": 200, "body": {"q": "red shirt"}, "text": "anything"},
    }
    again = {**old, "flaky": 2}
    new = {
        "default": err('[{"message": "Too small: expected number to be >=0"}]'),
        "custom": err('[{"message": "Invalid input: expected number, received string"}]'),
        "throws": {"<thrown>": {"name": "ZodError", "message": "Infinity"}},
        "route": {"status": 200, "body": [{"id": 1}, {"id": 2}], "text": "[...]"},
        "flaky": 3,
        "same": {"status": 200, "body": {"q": "red shirt"}, "text": "other wording"},
        "load ../src/schemas/draft": {"<thrown>": {"name": "TypeError", "message": "boom"}},
    }
    changes = compare(old, again, new, lits)
    assert [c.probe for c in changes] == ["custom", "throws", "route", "load ../src/schemas/draft"]
    assert signature("Some library sentence", lits) == "<text>"
    assert signature("red shirt", lits) == "red shirt"
    missing = compare({"a": 1}, {"a": 1}, {PROBE_FAILED: {"<thrown>": {}}}, lits)
    assert [(c.probe, c.new) for c in missing] == [
        ("a", "<not reached>"),
        (PROBE_FAILED, {"<thrown>": {}}),
    ]


def test_changes_that_fail_the_same_way_are_one_item_and_errors_are_shown_short() -> None:
    boom = {
        "<thrown>": {"name": "TypeError", "message": "Unexpected ? at index 15: /a/:m?; visit x"}
    }
    issue = {"name": "ZodError", "message": json.dumps([{"message": "Age must be a number"}])}
    changes = [
        Change("archive-1", {"status": 200}, boom),
        Change("archive-2", {"status": 200}, boom),
        Change("custom", {"error": issue}, {"error": {"name": "ZodError", "message": "[]"}}),
    ]
    text = check_text(changes, set(), 40)
    assert text.startswith("3 of 40 probes still behave differently from the old version:")
    assert "1. archive-1, archive-2\n" in text
    assert 'new: {"<thrown>": "TypeError: Unexpected ? at index 15: /a/:m?"}' in text
    assert 'old: {"error": "ZodError: Age must be a number"}' in text
    note = behaviour_note(changes, set(), 40)
    assert "3 now behave differently" in note and "check_behaviour reruns the probes" in note
    assert "none changed" in behaviour_note([], set(), 40)
    assert check_text([], set(), 40) == "All 40 probes behave as they did on the old version."


def test_real_breaks_rank_above_the_probes_own_crashes() -> None:
    # zod run 26's PR body: four probes broke on their own `.errors[0]` and filled the list, so the
    # three real breaks (a lost message, two values now rejected) were "not shown"
    lits = {"Age must be a number"}
    own = [
        Change(
            f"error_code_{k}",
            f"CODE_{k}",
            {"<thrown>": f"TypeError: Cannot read properties of undefined (reading '{n}')"},
        )
        for n, k in enumerate(["a", "b", "c", "d"])
    ]
    renamed = [
        Change("retries_code", "invalid_string", "invalid_format"),
        Change("loglevel_code", "invalid_enum_value", "invalid_value"),
    ]
    lost = Change(
        "profile_age_text",
        {"name": "ZodError", "message": "Age must be a number"},
        {"name": "ZodError", "message": "Invalid input: expected number"},
    )
    rejected = [
        Change(
            "price_no_max",
            {"min": 0, "max": "<Infinity>"},
            {"name": "ZodError", "message": "Infinity"},
        ),
        Change("seed_order_id", {"id": "x-1"}, {"name": "ZodError", "message": "Invalid UUID"}),
    ]
    route = Change(
        "load ../src/app",
        "<loaded fine>",
        {"<thrown>": {"name": "TypeError", "message": "Unexpected ? at index 3"}},
    )
    changes = own + renamed + [lost] + rejected + [route]
    assert [rank(c, lits) for c in changes] == [3, 3, 3, 3, 2, 2, 0, 1, 1, 1]

    text = summary(changes, lits)
    head = text.split("[")[0]
    assert text.index("profile_age_text") < text.index("price_no_max") < text.index("retries_code")
    assert "seed_order_id" in head and "load ../src/app" in head  # a real TypeError is not demoted
    first_own = text.find("error_code_a")
    assert first_own == -1 or text.index("retries_code") < first_own
    assert PROBE_OWN not in head.split("retries_code")[0]
