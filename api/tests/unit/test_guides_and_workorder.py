"""D-30: finding official migration guides, splitting them by API name, and the work order."""

import json
import re

import httpx
import pytest

from warden.integrations.docs_source import HttpDocsFetcher, github_repo, raw_url
from warden.upgrade.guides import (
    GUIDE_OVERRIDES,
    Guide,
    changelog_for_majors,
    load_guides,
    parse_changes,
    split_sections,
)
from warden.upgrade.workorder import build_work_order, error_tokens, parse_errors

GUIDE = """---
title: Migration guide
---
import { Alert } from "./alert";

# Migrating to v4

Intro text.

## `ZodError`

### drops `.errors`

Use `.issues` instead.

#### How to update

```diff
-err.errors
+err.issues
```

## `z.number()`

### no infinite values

`POSITIVE_INFINITY` is rejected now.

## Pluralized method names

<Alert type="info">
`req.acceptsLanguage()` is replaced by `req.acceptsLanguages()`.
</Alert>

```diff
-  req.acceptsLanguage('en');
+  req.acceptsLanguages('en');
```

## Installation

Run `npm install`.
"""


class FakeDocs:
    def __init__(self, pages: dict[str, str]) -> None:
        self.pages = pages
        self.asked: list[str] = []

    def get_text(self, url: str) -> str | None:
        self.asked.append(url)
        return self.pages.get(url)


def test_package_changes_are_parsed_and_only_major_bumps_kept() -> None:
    changes = parse_changes(
        "express 4.22.3 -> 5.3.0; @types/express ^4.17.25 -> ^5.0.6; x 1.0.0 -> 1.2.0"
    )
    assert [(c.name, c.from_major, c.to_major) for c in changes] == [
        ("express", 4, 5),
        ("@types/express", 4, 5),
    ]


def test_sections_are_keyed_by_the_api_names_in_their_headings() -> None:
    sections = split_sections(GUIDE)
    titles = [s.title for s in sections]
    assert titles == [
        "`ZodError`",
        "`ZodError` > drops `.errors`",
        "`z.number()`",
        "`z.number()` > no infinite values",
        "Pluralized method names",
        "Installation",
    ]
    errors = sections[1]
    assert "errors" in errors.heading_tokens and errors.search == r"\.errors\b"
    assert "#### How to update" in errors.text  # deeper headings stay inside their section
    assert "import {" not in errors.text and "title:" not in sections[0].text
    # a child with no API name of its own inherits the parent's
    assert sections[3].search == sections[2].search == r"\.number\("
    # an API named only in the guide's diff: removed and not added back
    assert sections[4].search == r"\.acceptsLanguage\("
    assert "<Alert" not in sections[4].text
    assert sections[5].search == ""
    assert [s.number for s in split_sections(GUIDE, start=10)][:2] == [10, 11]


def test_long_sections_are_cut_at_a_line() -> None:
    body = "\n".join(f"line {i} " + "x" * 80 for i in range(60))
    (section,) = split_sections(f"## Big\n\n{body}\n")
    assert len(section.text) <= 2_600 and section.text.endswith("[... section cut]")


def test_changelog_keeps_every_major_crossed_by_the_upgrade() -> None:
    log = (
        "# Changelog\n## 11.0\n- eleven\n## 10.4\n- ten four\n## v8.0.0\n- eight\n"
        "## 7.0.0\n- seven\n## v6 - 2020-07\n- six\n## [5.1.0](https://x)\n- five\n"
    )
    kept = changelog_for_majors(log, 6, 11)
    assert all(w in kept for w in ("eleven", "ten four", "eight", "seven"))
    assert "six" not in kept and "five" not in kept
    assert changelog_for_majors(log, 6, 7).count("- ") == 1  # a single-major step: only 7


def test_github_repository_parsing_rejects_other_hosts() -> None:
    assert github_repo("git+https://github.com/colinhacks/zod.git") == ("colinhacks", "zod", "")
    assert github_repo({"url": "github.com/a/b", "directory": "packages/core"}) == (
        "a",
        "b",
        "packages/core",
    )
    assert github_repo("github:owner/repo") == ("owner", "repo", "")
    assert github_repo("https://gitlab.com/a/b") is None
    assert github_repo({"url": "https://github.com/a/b", "directory": "../../etc"}) is None
    with pytest.raises(ValueError):
        raw_url("a", "b", "v1", "../secret")


def test_fetcher_only_talks_to_the_registry_and_raw_github() -> None:
    seen: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(str(request.url))
        return httpx.Response(404 if "missing" in str(request.url) else 200, text="doc")

    fetch = HttpDocsFetcher(client=httpx.Client(transport=httpx.MockTransport(handler)))
    assert fetch.get_text("https://raw.githubusercontent.com/a/b/v1/MIGRATION.md") == "doc"
    assert fetch.get_text("https://registry.npmjs.org/missing/1.0.0") is None
    for bad in ("https://evil.example/x", "http://registry.npmjs.org/zod", "file:///etc/passwd"):
        with pytest.raises(ValueError):
            fetch.get_text(bad)
    assert len(seen) == 2


def test_pinned_override_wins_and_type_packages_get_no_guide() -> None:
    url = GUIDE_OVERRIDES[("express", 5)].url
    docs = FakeDocs({url: GUIDE})
    changes = parse_changes("express 4.22.3 -> 5.3.0; @types/express 4.17.25 -> 5.0.6")
    (guide,) = load_guides(changes, docs)
    assert guide.package == "express" and guide.source_url == url
    assert guide.page == "https://expressjs.com/en/guide/migrating-5.html"
    assert len(guide.sha256) == 64 and len(guide.sections) == 6
    assert docs.asked == [url]


def test_any_package_guide_is_discovered_in_its_repository_at_the_release_tag() -> None:
    meta = "https://registry.npmjs.org/left-pad/2.0.0"
    found = "https://raw.githubusercontent.com/acme/left-pad/v2.0.0/UPGRADING.md"
    docs = FakeDocs(
        {
            meta: json.dumps({"repository": {"url": "git+https://github.com/acme/left-pad.git"}}),
            found: GUIDE,
        }
    )
    (guide,) = load_guides(parse_changes("left-pad 1.3.0 -> 2.0.0"), docs)
    assert guide.source_url == found and guide.title == "left-pad UPGRADING.md (v2.0.0)"
    # MIGRATION.md and MIGRATING.md were tried first, at each tag spelling
    assert docs.asked.index(found) > docs.asked.index(
        "https://raw.githubusercontent.com/acme/left-pad/v2.0.0/MIGRATION.md"
    )


def test_no_guide_anywhere_gives_an_empty_list() -> None:
    assert load_guides(parse_changes("left-pad 1.3.0 -> 2.0.0"), FakeDocs({})) == []


def test_guides_survive_a_json_round_trip() -> None:
    guide = Guide("zod", "t", "u", "p", "0" * 64, tuple(split_sections(GUIDE)))
    assert Guide.from_json(json.loads(json.dumps(guide.to_json()))) == guide


# --- work order ---------------------------------------------------------------------------------

REPORT = """FAILED (exit code 1)
TypeScript errors: 3 in 2 files (tests did not run):
src/errors.ts
  line 2: TS2339 Property 'errors' does not exist on type 'ZodError<unknown>'.
  line 3: TS2678 Type '"invalid_string"' is not comparable to type 'string'.
src/weird.ts
  line 1: TS2304 Cannot find name 'mystery'.
"""

FILES = {
    "src/errors.ts": (
        "import { z } from 'zod';\nfor (const i of err.errors) {}\ncase 'invalid_string':\n"
    ),
    "src/weird.ts": "mystery();\n",
    "src/pricing.ts": "export const Price = z.number().min(0);\n",
    "src/greeting.ts": "const lang = req.acceptsLanguage('en');\n",
    "test/pricing.test.ts": "z.number()\n",
}


class FakeCode:
    def source_lines(self, refs: list[tuple[str, int]]) -> list[str]:
        return [(FILES.get(f, "").splitlines() + [""] * n)[n - 1] if n > 0 else "" for f, n in refs]

    def grep_code(self, pattern: str) -> list[str]:
        rx = re.compile(pattern)
        return [
            f"{f}:{n}:{ln}"
            for f, text in sorted(FILES.items())
            if not f.startswith("test/")
            for n, ln in enumerate(text.splitlines(), 1)
            if rx.search(ln)
        ]


def test_errors_are_parsed_from_the_compact_report_and_tokens_skip_type_words() -> None:
    errors = parse_errors(REPORT)
    assert [(f, n) for f, n, _ in errors] == [
        ("src/errors.ts", 2),
        ("src/errors.ts", 3),
        ("src/weird.ts", 1),
    ]
    assert error_tokens(errors[0][2]) == {"errors"}  # ZodError<unknown> is not an identifier
    assert error_tokens("Type '\"invalid_string\"' is not comparable to type 'string'.") == {
        "invalid_string"
    }


def test_work_order_matches_errors_and_flags_silent_changes_by_exact_names() -> None:
    guide = Guide(
        "zod",
        "Zod 4 guide",
        "src",
        "https://zod.dev/v4/changelog",
        "a" * 64,
        tuple(split_sections(GUIDE)),
    )
    order = build_work_order([guide], REPORT, FakeCode())
    text = order.text
    assert (order.errors, order.matched) == (3, 1)
    assert "1. src/errors.ts:2 TS2339 Property 'errors'" in text
    assert "code: for (const i of err.errors) {}" in text
    assert "guide: [2] drops `.errors`" in text
    assert "3. src/weird.ts:1" in text and "no section matched" in text
    # silent changes: no error, but the line uses an API whose section title says it changed
    assert "src/pricing.ts:1 code: export const Price = z.number().min(0);" in text
    assert "[4] no infinite values" in text
    assert "src/greeting.ts:1" in text and "[5] Pluralized method names" in text
    assert "test/pricing.test.ts" not in text  # tests are never work items
    assert "     +err.issues" in text  # the guide's own example, once
    assert text.count("+err.issues") == 1
    assert "guide [4] says: `POSITIVE_INFINITY` is rejected now." in text  # no example: gist
    assert "All guide sections (read_guide(n) to read one): [1] `ZodError`" in text
    assert "Guide: Zod 4 guide, https://zod.dev/v4/changelog (sha256 aaaaaaaaaaaa" in text


def test_work_order_without_a_guide_or_errors() -> None:
    order = build_work_order(
        [], "FAILED (exit code 1)\n FAIL test/a.test.ts > [E5] numeric ids\n", FakeCode()
    )
    assert "No official migration guide was found" in order.text
    assert "The code compiles; these tests fail:" in order.text
    assert "[E5] numeric ids" in order.text
    assert order.errors == 0 and order.checks == 0
