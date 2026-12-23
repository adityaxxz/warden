"""In-memory fake repository and tools for tests, CI and chaos runs. Never touches the network.

Side-effecting calls (push, PR, comment) need an idempotency key. Every attempt is recorded in
`attempts`; the effect is applied once per key and recorded in `effects`. The chaos harness (2.4)
counts both: a repeated key in `attempts` means a step re-ran after a crash, and more than one
entry per key in `effects` would be a real duplicate side effect.
"""

import threading
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

from pydantic import BaseModel

from warden.tools.base import ToolError, ToolResult
from warden.tools.file_view import file_part
from warden.tools.specs import (
    TOOLS,
    GitPushArgs,
    OpenPrArgs,
    PostCommentArgs,
    ReadFileArgs,
    ReplaceInFileArgs,
    SearchCodeArgs,
    WriteFileArgs,
)

MAX_SEARCH_MATCHES = 20


@dataclass
class FakeCall:
    tool: str
    key: str
    args: dict[str, Any]


@dataclass
class FakePR:
    number: int
    branch: str
    title: str
    body: str
    comments: list[str] = field(default_factory=list[str])


class FakeRepo:
    """A repository as a dict of files plus remote branches and PRs.

    `test_expectations` maps path -> text that must appear in that file for `run_tests` to pass,
    which lets a script model "the fix makes the tests green".
    """

    def __init__(
        self,
        files: dict[str, str],
        *,
        test_expectations: dict[str, str] | None = None,
        default_branch: str = "main",
    ) -> None:
        self.files = dict(files)
        self.test_expectations = dict(test_expectations or {})
        self.default_branch = default_branch
        self.branches: dict[str, dict[str, str]] = {default_branch: dict(files)}
        self.prs: dict[int, FakePR] = {}
        self.attempts: list[FakeCall] = []
        self.effects: list[FakeCall] = []
        self._results: dict[str, ToolResult] = {}
        self._lock = threading.Lock()
        self._handlers: dict[str, Callable[[Any], str]] = {
            "read_file": self._read_file,
            "write_file": self._write_file,
            "replace_in_file": self._replace_in_file,
            "search_code": self._search_code,
            "run_tests": self._run_tests,
            "git_push": self._git_push,
            "open_pr": self._open_pr,
            "post_comment": self._post_comment,
        }

    def execute(self, name: str, args: BaseModel, idempotency_key: str | None) -> ToolResult:
        handler = self._handlers.get(name)
        if handler is None:
            return ToolResult(ok=False, output=f"tool '{name}' is not available in this repo")
        if not TOOLS[name].side_effecting:
            return self._run(handler, args)
        if not idempotency_key:
            return ToolResult(ok=False, output=f"{name} requires an idempotency key")
        with self._lock:
            self.attempts.append(FakeCall(name, idempotency_key, args.model_dump()))
            earlier = self._results.get(idempotency_key)
            if earlier is not None:
                return earlier.model_copy(update={"replayed": True})
            result = self._run(handler, args)
            if result.ok:  # a failed call changed nothing, so a retry may legitimately run it
                self.effects.append(FakeCall(name, idempotency_key, args.model_dump()))
                self._results[idempotency_key] = result
            return result

    # --- persistence (the chaos harness keeps repo state outside the worker process) -----------

    def to_state(self) -> dict[str, Any]:
        return {
            "files": self.files,
            "test_expectations": self.test_expectations,
            "default_branch": self.default_branch,
            "branches": self.branches,
            "prs": {str(n): vars(pr) for n, pr in self.prs.items()},
            "attempts": [vars(c) for c in self.attempts],
            "effects": [vars(c) for c in self.effects],
            "results": {k: r.model_dump() for k, r in self._results.items()},
        }

    @classmethod
    def from_state(cls, state: dict[str, Any]) -> "FakeRepo":
        repo = cls({}, test_expectations=state["test_expectations"])
        repo.default_branch = state["default_branch"]
        repo.files = dict(state["files"])
        repo.branches = {b: dict(f) for b, f in state["branches"].items()}
        repo.prs = {int(n): FakePR(**pr) for n, pr in state["prs"].items()}
        repo.attempts = [FakeCall(**c) for c in state["attempts"]]
        repo.effects = [FakeCall(**c) for c in state["effects"]]
        repo._results = {k: ToolResult.model_validate(r) for k, r in state["results"].items()}
        return repo

    def policy_text(self) -> str | None:
        return self.branches[self.default_branch].get(".warden/policy.yaml")

    def changed_files(self) -> list[str]:
        base = self.branches[self.default_branch]
        return sorted(
            p for p in base.keys() | self.files.keys() if base.get(p) != self.files.get(p)
        )

    def close(self) -> None:
        pass  # nothing to release

    @staticmethod
    def _run(handler: Callable[[Any], str], args: BaseModel) -> ToolResult:
        try:
            return ToolResult(ok=True, output=handler(args))
        except ToolError as e:
            return ToolResult(ok=False, output=str(e))

    # --- D-59: put earlier files back --------------------------------------------------------

    def written_files(self) -> dict[str, str]:
        start = self.branches[self.default_branch]
        return {p: c for p, c in self.files.items() if start.get(p) != c}

    def rewind(self, files: dict[str, str]) -> None:
        self.files = dict(self.branches[self.default_branch]) | files

    # --- read-only and workspace tools ------------------------------------------------------

    def _read_file(self, a: ReadFileArgs) -> str:
        if a.path not in self.files:
            raise ToolError(f"no such file: {a.path}")
        text = self.files[a.path]
        if a.start_line is None and a.end_line is None:
            return text  # whole, as the rule-retention eval has always had it
        return file_part(text, a, 4_000)

    def _write_file(self, a: WriteFileArgs) -> str:
        self.files[a.path] = a.content
        return f"wrote {len(a.content)} characters to {a.path}"

    def _replace_in_file(self, a: ReplaceInFileArgs) -> str:
        current = self.files.get(a.path)
        if current is None:
            raise ToolError(f"no such file: {a.path}")
        count = current.count(a.old_text) if a.old_text else 0
        if count != 1:
            raise ToolError(f"old_text must appear exactly once in {a.path} (found {count})")
        self.files[a.path] = current.replace(a.old_text, a.new_text, 1)
        return f"replaced 1 occurrence in {a.path}"

    def _search_code(self, a: SearchCodeArgs) -> str:
        if not a.query:
            raise ToolError("query must not be empty")
        hits = [
            f"{path}:{n}: {line.strip()}"
            for path in sorted(self.files)
            for n, line in enumerate(self.files[path].splitlines(), start=1)
            if a.query in line
        ]
        if not hits:
            return "no matches"
        more = len(hits) - MAX_SEARCH_MATCHES
        shown = hits[:MAX_SEARCH_MATCHES]
        return "\n".join(shown) + (f"\n... {more} more matches" if more > 0 else "")

    def _run_tests(self, _: BaseModel) -> str:
        failures = [
            f"{path}: expected to contain {needle!r}"
            for path, needle in sorted(self.test_expectations.items())
            if needle not in self.files.get(path, "")
        ]
        if failures:
            return "FAILED\n" + "\n".join(failures)
        return f"PASSED ({len(self.test_expectations)} checks)"

    # --- side-effecting tools ---------------------------------------------------------------

    def _git_push(self, a: GitPushArgs) -> str:
        self.branches[a.branch] = dict(self.files)
        return f"pushed {len(self.files)} files to {a.branch}"

    def _open_pr(self, a: OpenPrArgs) -> str:
        if a.branch not in self.branches:
            raise ToolError(f"branch {a.branch} has not been pushed")
        if a.branch == self.default_branch:
            raise ToolError("cannot open a pull request from the default branch")
        number = len(self.prs) + 1
        self.prs[number] = FakePR(number, a.branch, a.title, a.body)
        return f"opened PR #{number} from {a.branch}"

    def _post_comment(self, a: PostCommentArgs) -> str:
        pr = self.prs.get(a.pr_number)
        if pr is None:
            raise ToolError(f"no pull request #{a.pr_number}")
        pr.comments.append(a.body)
        return f"commented on PR #{a.pr_number}"
