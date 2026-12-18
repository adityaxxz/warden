"""D-36: codemod rewrites and route lines in the work order, guide examples, the push hold, and
edits that only silence the compiler."""

import json
import re

from warden.agent.loop import forget_after_write, hold_notice
from warden.llm.types import ToolCall
from warden.tools.edit_checks import check_edit, config_loosening_edit, silencing_edit
from warden.upgrade.guides import (
    GUIDE_OVERRIDES,
    Guide,
    pin_searches,
    section_example,
    split_sections,
)
from warden.upgrade.workorder import build_work_order, parse_codemod_diff

ROUTE_GUIDE = """# Migrating to 5

## Changed

### Path route matching syntax

- The optional character `?` is no longer supported, use braces instead.

  ```diff
  -app.get('/:file.:ext?', async (req, res) => {
  +app.get('/:file{.:ext}', async (req, res) => {
  ```

- The wildcard `*` must have a name.

  ```diff
  -app.get('/*', async (req, res) => {
  +app.get('/*splat', async (req, res) => {
  ```

### req.params

Unmatched parameters are omitted.

```js
console.dir(req.params);
```

## Error customization

### drops `invalid_type_error`

Use `error` instead.

```diff
-z.number({ invalid_type_error: "Not a number" })
+z.number({ error: "Not a number" })
```
"""

FILES = {
    "src/archive.ts": (
        "export function registerArchive(app) {\n"
        '  app.get("/archive/:month?", (req, res) => {\n'
        '    res.json({ month: req.params.month ?? "latest" });\n'
        "  });\n}\n"
    ),
    "src/files.ts": '  app.get("/files/*", (req, res) => {\n',
    "src/profile.ts": "export const P = z.object({\n  age: z.int(),\n});\n",
}

REPORT = """FAILED (exit code 1)
TypeScript errors: 1 in 1 files (tests did not run):
src/archive.ts
  line 3: TS2551 Property 'month' does not exist on type '{ "month?": string; }'.
"""

CODEMOD_DIFF = """diff --git a/src/profile.ts b/src/profile.ts
index 1..2 100644
--- a/src/profile.ts
+++ b/src/profile.ts
@@ -2 +2 @@ export const P = z.object({
-  age: z.number({ invalid_type_error: "Age must be a number" }),
+  age: z.int(),
"""


class FakeCode:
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


def _guide() -> Guide:
    pins = GUIDE_OVERRIDES[("express", 5)].search
    sections = pin_searches(split_sections(ROUTE_GUIDE), pins)
    return Guide("express", "Express 5 guide", "src", "https://page", "b" * 64, tuple(sections))


def test_pinned_search_covers_a_section_with_no_api_name() -> None:
    plain = {s.title: s.search for s in split_sections(ROUTE_GUIDE)}
    assert plain["Changed > Path route matching syntax"] == ""
    pinned = {s.title: s.search for s in _guide().sections}
    rx = re.compile(pinned["Changed > Path route matching syntax"])
    for route in ('"/archive/:month?"', '"/invoices/:num(\\\\d+)"', "'/files/*'"):
        assert rx.search(f"app.get({route}, h)"), route
    for fine in ('"/archive{/:month}"', '"/files/*splat"', '"/users/:handle"', "a ? b : c"):
        assert not rx.search(f"app.get({fine}, h)"), fine
    assert pinned["Changed > req.params"] == r"\.params\b"  # API names still win


def test_section_example_picks_the_block_about_the_line() -> None:
    (route,) = [s for s in split_sections(ROUTE_GUIDE) if s.title.endswith("syntax")]
    optional = section_example(route.text, 'app.get("/archive/:month?", (req, res) => {')
    assert optional.startswith("-app.get('/:file.:ext?'") and "{.:ext}" in optional
    wildcard = section_example(route.text, 'app.get("/files/*", (req, res) => {')
    assert "/*splat" in wildcard
    assert section_example(route.text).startswith("-app.get('/:file.:ext?'")  # no code: first
    assert section_example("## No code here\n\nJust words.", "x") == ""


def test_codemod_diff_pairs_old_and_new_lines() -> None:
    assert parse_codemod_diff(CODEMOD_DIFF) == [
        (
            "src/profile.ts",
            2,
            '  age: z.number({ invalid_type_error: "Age must be a number" }),',
            "  age: z.int(),",
            "  age: z.int(),",
        )
    ]
    multi = (
        "+++ b/src/s.ts\n@@ -3 +3,3 @@\n-name: z.string({ a: 1 }),\n"
        "+name: z.string({\n+  b: 1,\n+}),\n"
    )
    ((path, line, old, new, first),) = parse_codemod_diff(multi)
    assert (path, line, old) == ("src/s.ts", 3, "name: z.string({ a: 1 }),")
    assert new == "name: z.string({ b: 1, })," and first == "name: z.string({"
    assert parse_codemod_diff("") == []


def test_work_order_shows_the_route_above_the_error_codemod_rewrites_and_flags_them() -> None:
    order = build_work_order([_guide()], REPORT, FakeCode(), CODEMOD_DIFF)
    text = order.text
    # the error, with the line above it, both sections and the guide's own fix for `?`
    assert '   above: app.get("/archive/:month?", (req, res) => {' in text
    assert "guide: [3] req.params; [2] Path route matching syntax" in text
    assert "     +app.get('/:file{.:ext}', async (req, res) => {" in text
    # the codemod's rewrite, old and new, with the section about the dropped param
    assert "The codemod rewrote these lines" in text
    assert '   before: age: z.number({ invalid_type_error: "Age must be a number" }),' in text
    assert "   now:    age: z.int()," in text
    assert '     +z.number({ error: "Not a number" })' in text
    # the route above the error is shown with it (and flagged), not repeated as a check;
    # a silent route change elsewhere becomes a check
    assert "src/archive.ts:2 code:" not in text
    assert "src/files.ts:1 code:" in text and "+app.get('/*splat'" in text
    assert "Warden holds your first git_push" in text
    assert order.flagged == [
        ("src/archive.ts", 'app.get("/archive/:month?", (req, res) => {'),  # the error's cause
        ("src/profile.ts", "age: z.int(),"),
        ("src/files.ts", 'app.get("/files/*", (req, res) => {'),
    ]
    assert order.checks == 2


def test_parent_headings_and_patterns_all_over_the_code_raise_no_checks() -> None:
    guide = """## `z.string()` updates

### stricter `.uuid()`

Use `z.guid()` for any 8-4-4-4-12 pattern.
"""
    files = {"src/a.ts": "\n".join(f"x{i}: z.string()," for i in range(3)) + "\nid: z.uuid(),\n"}

    class Code(FakeCode):
        def grep_code(self, pattern: str) -> list[str]:
            rx = re.compile(pattern)
            return [
                f"src/a.ts:{n}:{ln}"
                for n, ln in enumerate(files["src/a.ts"].splitlines(), 1)
                if rx.search(ln)
            ]

    g = Guide("zod", "t", "u", "p", "c" * 64, tuple(split_sections(guide)))
    order = build_work_order([g], "PASSED", Code())
    assert order.flagged == [("src/a.ts", "id: z.uuid(),")]  # not the three z.string() lines


def test_silencing_edits_are_recognised_and_real_fixes_are_not() -> None:
    route = '  app.get("/archive/:month?", (req, res) => {'
    typed = '  app.get<{ month?: string }>("/archive/:month?", (req, res) => {'
    why = silencing_edit(route, typed)
    assert why is not None and "an explicit type argument" in why
    assert silencing_edit(route, '  app.get("/archive{/:month}", (req, res) => {') is None
    cast = silencing_edit("const q = req.query.q;", "const q = req.query.q as string;")
    assert cast is not None and "a cast" in cast
    ignore = silencing_edit("x = f(a);\n", "// @ts-ignore\nx = f(a);\n")
    assert ignore is not None and "@ts-ignore" in ignore
    anys = silencing_edit("function f(req) {}", "function f(req: any) {}")
    assert anys is not None and "any" in anys
    # a real change that happens to include a cast, and code that already had one, are fine
    assert silencing_edit('const q = req.param("q");', "const q = req.query.q as string;") is None
    already = "const s = (req.query as Q).filter;\nconst a = 1;\n"
    assert silencing_edit(already, already.replace("a = 1", "a = 2")) is None
    old_files = '  app.get<{ 0: string }>("/files/*", (req, res) => {'
    new_files = '  app.get<{ splat: string[] }>("/files/*splat", (req, res) => {'
    assert silencing_edit(old_files, new_files) is None


def _sig(tool: str, **args: str) -> str:
    return tool + json.dumps(args, sort_keys=True)


def test_a_write_forgets_only_the_reads_it_can_change() -> None:
    seen = {
        _sig("read_file", path="src/a.ts"): 2,
        _sig("read_file", path="src/b.ts"): 2,
        _sig("run_tests"): 3,
        _sig("search_code", query="x"): 3,
        _sig("read_guide", section="4"): 3,
        _sig("api_lookup", name="Request"): 3,
    }
    write = ToolCall(id="w", name="replace_in_file", arguments={"path": "src/a.ts"})
    forget_after_write(seen, write)
    assert sorted(seen) == sorted(
        [
            _sig("read_file", path="src/b.ts"),
            _sig("read_guide", section="4"),
            _sig("api_lookup", name="Request"),
        ]
    )
    deps = ToolCall(id="d", name="write_file", arguments={"path": "package.json"})
    forget_after_write(seen, deps)
    assert _sig("api_lookup", name="Request") not in seen


def test_hold_notice_lists_the_unchanged_lines() -> None:
    text = hold_notice([("src/profile.ts", "  age: z.int(),")])
    assert text.startswith("not pushed yet: the work order flagged these 1 line(s)")
    assert "- src/profile.ts: age: z.int()," in text
    assert "call git_push again" in text


APOLLO_TSCONFIG = """{
  "extends": "@tsconfig/node24/tsconfig.json",
  "compilerOptions": {
    "outDir": "dist",
    // a comment, and a trailing comma below
    "sourceRoot": "/",
  }
}
"""


def test_tsconfig_edits_that_switch_checks_off_are_recognised() -> None:
    # the after-fix Apollo run 1 edit (2026-12-17): strict inherited from extends, turned off here
    loosened = APOLLO_TSCONFIG.replace(
        '"sourceRoot": "/",', '"sourceRoot": "/",\n    "noImplicitAny": false'
    )
    why = config_loosening_edit("tsconfig.json", APOLLO_TSCONFIG, loosened)
    assert why == (
        "it sets noImplicitAny off in tsconfig.json, which turns type checks off for the whole "
        "project"
    )
    assert check_edit("tsconfig.json", APOLLO_TSCONFIG, loosened) == why
    strict = '{"compilerOptions": {"strict": true, "outDir": "dist"}}'
    gone = config_loosening_edit(
        "packages/a/tsconfig.build.json", strict, '{"compilerOptions": {}}'
    )
    assert gone is not None and "strict off" in gone
    skip = config_loosening_edit(
        "tsconfig.json", strict, strict.replace('"outDir"', '"skipLibCheck": true, "outDir"')
    )
    assert skip is not None and "skipLibCheck on" in skip
    # a brand new tsconfig that sets a flag false is loosening too
    assert config_loosening_edit("tsconfig.json", "", '{"compilerOptions": {"strict": false}}')


def test_tsconfig_edits_that_keep_the_checks_pass() -> None:
    newer = APOLLO_TSCONFIG.replace("node24", "node22").replace('"dist"', '"build"')
    assert config_loosening_edit("tsconfig.json", APOLLO_TSCONFIG, newer) is None
    tighter = '{"compilerOptions": {"strict": true, "noUncheckedIndexedAccess": true}}'
    assert (
        config_loosening_edit("tsconfig.json", '{"compilerOptions": {"strict": true}}', tighter)
        is None
    )
    # a file that does not parse is the compiler's to report; other files are not configs
    assert config_loosening_edit("tsconfig.json", APOLLO_TSCONFIG, "{ broken") is None
    assert (
        config_loosening_edit(
            "src/tsconfig-helpers.ts", "", '{"compilerOptions": {"strict": false}}'
        )
        is None
    )
    assert (
        check_edit("src/a.ts", "x = f(a);", "x = f(a) as any;") is not None
    )  # code checks still run


def test_a_second_copy_of_an_existing_suppression_is_refused_not_a_crash() -> None:
    # martian (2026-12-18): the file already had one `@ts-expect-error`; an edit adding a second
    # raised StopIteration inside the check and crashed the job instead of being refused.
    old = "// @ts-expect-error Typings are not perfect" + chr(10) + "a(x);" + chr(10)
    new = old + "// @ts-expect-error Typings are not perfect" + chr(10) + "b(y);" + chr(10)
    why = silencing_edit(old, new)
    assert why is not None and "@ts-expect-error" in why
    assert silencing_edit(old, old.replace("a(x)", "a(z)")) is None  # untouched suppression
    # swapping one suppression for another kind still adds one
    assert silencing_edit("f(x as any);", "// @ts-ignore" + chr(10) + "f(x);") is not None
