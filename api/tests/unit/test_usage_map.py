"""D-58: the usage map, reading a file in parts, and which results the model can still see."""

import json
import os
import shutil
import subprocess
from pathlib import Path

import pytest

from warden.context.manager import ContextManager
from warden.llm.types import Message, ToolCall
from warden.tools.base import ToolError
from warden.tools.fake import FakeRepo
from warden.tools.file_view import file_part
from warden.tools.specs import WHOLE_FILE_READ, ReadFileArgs, parse_args, tool_specs
from warden.upgrade.usage import USAGE, Site, UsageFacts, parse_usage, render_usage, summary

# --- the map in the brief ---------------------------------------------------------------------

SOURCE = [
    "import * as watch from 'watchlib';",
    "",
    "const pattern = path.join(dir, '*.ini');",
    "",
    "const watcher = watch.start(pattern);",
    "",
    "watcher.on('add', sync);",
]


def _facts(**kw: object) -> UsageFacts:
    base: dict[str, object] = {
        "analysed": True,
        "sites": [
            Site(file="src/a.ts", line=1, start=1, end=1, kind="import", name="watchlib"),
            Site(file="src/a.ts", line=5, start=5, end=5, kind="use", name="watch"),
            Site(
                file="src/a.ts", line=3, start=3, end=3, kind="input", name="pattern",
                via="watch.start",
            ),
            Site(file="src/a.ts", line=7, start=7, end=7, kind="result", name="watcher"),
        ],
        "code": {"src/a.ts": dict(enumerate(SOURCE, start=1))},
        "sizes": {"src/a.ts": 7},
        "configs": ["package.json", "tsconfig.json"],
    }  # fmt: skip
    return UsageFacts.model_validate(base | kw)


def test_the_map_shows_each_use_what_goes_in_and_what_comes_out() -> None:
    text = render_usage(_facts(), ["watchlib"])
    assert "Where this project uses watchlib" in text
    assert "src/a.ts (7 lines)" in text
    assert "line 5: uses watch\n" in text
    assert "line 3: pattern, passed to watch.start" in text
    assert "line 7: watcher, which holds or calls it" in text
    assert "    5| const watcher = watch.start(pattern);" in text
    assert "configuration (a break can be here instead): package.json, tsconfig.json" in text
    assert summary(_facts()) == (
        "1 uses in 1 files, 1 values passed in, 1 places one step out, 1 imports"
    )


def test_over_budget_the_uses_come_first_and_the_rest_are_named() -> None:
    text = render_usage(_facts(), ["watchlib"], budget=70)
    assert "watch.start(pattern)" in text  # the use itself is what the budget goes to
    assert "import * as watch" not in text
    assert "Also, not shown for space: src/a.ts:3, src/a.ts:7, src/a.ts:1" in text


def test_the_map_never_claims_what_was_not_checked() -> None:
    # nothing could be analysed: say nothing, rather than "nothing uses it"
    assert render_usage(_facts(analysed=False, sites=[]), ["watchlib"]) == ""
    assert summary(UsageFacts()).startswith("skipped")
    none = render_usage(_facts(sites=[]), ["watchlib"])
    assert none.startswith("No source file of this project imports watchlib directly")
    assert "tsconfig.json" in none  # so the break is probably in the configuration


# --- the script itself, on a small project (needs Node and a TypeScript with the JS API) --------

_TS = Path(__file__).parents[3] / "dashboard" / "node_modules"


@pytest.mark.skipif(
    shutil.which("node") is None or not (_TS / "typescript").is_dir(),
    reason="needs node and dashboard/node_modules/typescript",
)
def test_the_script_follows_names_not_text(tmp_path: Path) -> None:
    files = {
        "package.json": '{"name": "demo"}',
        "tsconfig.json": '{"compilerOptions": {"module": "commonjs", "types": []}, '
        '"include": ["src/**/*.ts"]}',
        "node_modules/watchlib/package.json": '{"name": "watchlib", "types": "index.d.ts"}',
        "node_modules/watchlib/index.d.ts": "export function start(p: string): Watcher;\n"
        "export interface Watcher { on(e: string, f: () => void): void }\n"
        "export interface Gone { x: 1 }\n",
        "src/main.ts": "import * as watch from 'watchlib';\n"
        "import {Gone} from 'watchlib';\n"
        "const pattern = 'conf/' + '*.ini';\n"
        "function boot() {\n"
        "  const watcher = watch.start(pattern);\n"
        "  watcher.on('add', () => {});\n"
        "}\n"
        "export const old = new Gone();\n"  # only a type in this version: broken here
        "boot();\n",
        "src/other.ts": "const watch = {start: (x: string) => x};\nwatch.start('mine');\n",
        "src/main.test.ts": "import {start} from 'watchlib';\nstart('x');\n",
    }
    for name, text in files.items():
        (tmp_path / name).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / name).write_text(text, encoding="utf-8")
    script = tmp_path / "usage.cjs"
    script.write_text(USAGE, encoding="utf-8")
    out = subprocess.run(  # noqa: S603
        [str(shutil.which("node")), str(script), json.dumps(["watchlib"])],
        cwd=tmp_path,
        env={**os.environ, "NODE_PATH": str(_TS)},
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=60,
        check=True,
    )
    facts = parse_usage(out.stdout)
    assert facts.analysed and facts.configs == ["package.json", "tsconfig.json"]
    assert {s.file for s in facts.sites} == {"src/main.ts"}  # not the namesake, not the test
    found = {(s.kind, s.name, s.line) for s in facts.sites}
    assert ("use", "watch", 5) in found
    assert ("use", "Gone", 8) in found  # a name the new version kept only as a type
    assert ("input", "pattern", 3) in found
    assert ("result", "watcher", 6) in found
    assert facts.code["src/main.ts"][5] == "  const watcher = watch.start(pattern);"


# --- reading a file in parts --------------------------------------------------------------------


def _read(text: str, limit: int = 400, **kw: int) -> str:
    return file_part(text, ReadFileArgs(path="src/a.ts", **kw), limit)


def test_a_short_file_is_shown_exactly_as_it_is() -> None:
    assert _read("a\n\tb  \n") == "a\n\tb  \n"


def test_a_long_file_says_what_is_shown_and_how_to_read_on() -> None:
    text = "\n".join(f"line {n}" for n in range(1, 101))
    seen: list[str] = []
    start: int | None = None
    for _ in range(20):
        part = _read(text, **({} if start is None else {"start_line": start}))
        assert len(part) <= 400
        header, _, body = part.partition("\n")
        seen += body.splitlines()
        assert "of 100" in header
        if "read on with" not in header:
            break
        start = int(header.rsplit("=", 1)[1].rstrip("]"))
    assert seen == text.splitlines()  # every line reachable, none twice


def test_a_range_shows_those_lines_ready_to_copy() -> None:
    text = "\n".join(f"  line {n}" for n in range(1, 301))
    assert _read(text, start_line=212, end_line=213) == (
        "[src/a.ts: lines 212-213 of 300]\n  line 212\n  line 213"
    )
    assert _read(text, start_line=299, end_line=999).endswith("line 299\n  line 300")
    with pytest.raises(ToolError, match="only 300 lines"):
        _read(text, start_line=301)
    with pytest.raises(ToolError, match="before start_line"):
        _read(text, start_line=5, end_line=4)


def test_one_huge_line_is_cut_and_reading_can_go_on() -> None:
    part = _read("x" * 5_000 + "\nend")
    assert "[... line cut]" in part and "read on with start_line=2" in part
    assert len(part) <= 440


def test_the_eval_episodes_keep_the_old_read_file() -> None:
    # results before and after D-58 stay comparable only if their prompts do not change
    assert set(WHOLE_FILE_READ.parameters["properties"]) == {"path"}
    offered = next(t for t in tool_specs() if t.name == "read_file")
    assert set(offered.parameters["properties"]) == {"path", "start_line", "end_line"}
    long = "\n".join("x" * 50 for _ in range(200))
    repo = FakeRepo({"a.ts": long})
    assert repo.execute("read_file", parse_args("read_file", {"path": "a.ts"}), None).output == long


# --- which results the model can still see --------------------------------------------------------


def _manager(**kw: int) -> ContextManager:
    return ContextManager(
        mode="pinned", goal="g", rules=[], tools=[], keep_raw_turns=1,
        summary_max_output_tokens=50, history_threshold=True, threshold=kw.pop("threshold", 400),
        ceiling=kw.pop("ceiling", None),
    )  # fmt: skip


def _read_turn(cm: ContextManager, n: int, text: str) -> int:
    call = ToolCall(id="call_0", name="read_file", arguments={"path": f"f{n}"})
    cm.append(
        Message(role="assistant", tool_calls=[call]),
        Message(role="tool", content=text, tool_call_id=call.id, name=call.name),
    )
    return len(cm.history) - 1


def test_a_result_is_in_view_until_a_compaction_folds_it() -> None:
    cm = _manager()
    first, second = _read_turn(cm, 1, "one " * 400), _read_turn(cm, 2, "two " * 400)
    assert cm.in_view(first) and cm.in_view(second)
    pending = cm.pending_compaction()
    assert pending is not None
    cm.apply(pending, "read f1", step=3, summary_tokens=1)
    assert not cm.in_view(first)  # only the summary mentions it now
    assert cm.in_view(second)
    assert not cm.in_view(99)


def test_a_result_cut_to_fit_is_not_in_view() -> None:
    cm = _manager(threshold=100_000, ceiling=1_000)
    big, small = _read_turn(cm, 1, "x" * 6_000), _read_turn(cm, 2, "short")
    assert "cut to fit" in cm.view()[big + 1].content
    assert not cm.in_view(big) and cm.in_view(small)
