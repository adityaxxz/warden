"""Edits that undo earlier edits (D-51): tell the agent when it switches back to old text.

Live run 2026-12-16 (jira, Warden arm, attempt 3) rewrote the same import lines six times,
switching between a few guesses, and ended with more errors than it started with. Each edit was
valid on its own; only the history shows it is going in circles. Warden keeps that history and
says, at the moment of the edit, which earlier step the text comes from and what run_tests
reported while it was there.

Part of the progress guard: Warden-arm upgrade jobs only (never evals or the plain arm).
"""

import hashlib
from dataclasses import dataclass, field
from typing import Any

MIN_CHARS = 8  # shorter texts (a bracket, a comma) come back for unrelated reasons

Progress = tuple[int, int] | None  # loop.run_progress: (2, compile errors), (1, failing tests)


def result_text(progress: tuple[int, int]) -> str:
    """A run_tests result in a few words, for messages to the agent and the timeline."""
    kind, count = progress
    if kind == 0:
        if count:
            return f"all tests passing, {count} other check{'' if count == 1 else 's'} failing"
        return "all tests passing"
    if count == 0:
        return "a test file that cannot load" if kind == 2 else "only a later check failing"
    what = "compile error" if kind == 2 else "failing test"
    return f"{count} {what}{'' if count == 1 else 's'}"


def describe(progress: Progress) -> str:
    if progress is None:
        return "no run_tests had run yet"
    if progress == (0, 0):
        return "run_tests passed"
    return f"the last run_tests before it was replaced reported {result_text(progress)}"


def _key(text: str) -> str:
    return hashlib.sha256(" ".join(text.split()).encode()).hexdigest()


@dataclass
class EditHistory:
    # (path, text key) -> (step it was removed, progress while it was in place)
    _removed: dict[tuple[str, str], tuple[int, Progress]] = field(
        default_factory=dict[tuple[str, str], tuple[int, Progress]]
    )
    _current: dict[str, str] = field(default_factory=dict[str, str])  # path -> last written key

    def record(self, tool: str, args: dict[str, Any], step: int, progress: Progress) -> str | None:
        """A successful edit: a note when it brings back text an earlier edit removed."""
        path = str(args.get("path", ""))
        if tool == "replace_in_file":
            old, new = str(args.get("old_text", "")), str(args.get("new_text", ""))
            note = self._note(path, new, step)
            if len(old.strip()) >= MIN_CHARS:
                self._removed[path, _key(old)] = (step, progress)
            return note
        if tool == "write_file":
            content = str(args.get("content", ""))
            note = self._note(path, content, step)
            if (before := self._current.get(path)) is not None:
                self._removed[path, before] = (step, progress)
            self._current[path] = _key(content)
            return note
        return None

    def _note(self, path: str, text: str, step: int) -> str | None:
        if len(text.strip()) < MIN_CHARS:
            return None
        earlier = self._removed.get((path, _key(text)))
        if earlier is None:
            return None
        removed_at, progress = earlier
        return (
            f"Warden: this puts back text in {path} that your edit at step {removed_at} replaced "
            f"({describe(progress)}). You are switching between versions you already tried: "
            "check the work order and the error messages for a different fix."
        )
