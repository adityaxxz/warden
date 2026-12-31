"""The done check (D-66): what worked before the upgrade has to work after it.

Passing tests are not a working project. A live run of 2026-12-29 passed 15 of 15 tests and CI
while `npm run build` was broken, and the action would have shipped its old code. Running every
project's build blindly is no answer either: some need secrets or a service the sandbox does not
have. So the old version decides. Its own lint, type check and build run once in its checkout; the
ones that pass there are required of the upgrade, the others are named in the pull request.

Before a push the required checks and the tests run in a clean checkout of exactly the files to be
pushed, installed from the lockfile, so nothing a command or an earlier build left behind can help.
Nothing here knows a package or a project.
"""

import json
import re
import shlex
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import Any

from pydantic import BaseModel, Field, TypeAdapter

from warden.integrations.e2b_sandbox import SandboxHandle
from warden.tools.shell import Bounded, run_bounded

CHECK_DIR = "/home/user/check"  # the clean checkout, beside the repository
# In this order: a linter or test runner that looks everywhere would trip over the build's output.
SCRIPTS = ("lint", "typecheck", "build")
CHECK_TIMEOUT_S = 240
START_SECONDS = 8
HEAD_CHARS = 5_000  # kept of a check's output; `failures` cuts it to what the agent can use
TAIL_CHARS = 3_000

# As in run_tests' CHECK_SCRIPT: a build that is only a TypeScript compile runs before the tests.
_BUNDLER = re.compile(r"\b(next|vite|webpack|rollup|esbuild|parcel|turbo|nx)\b")
_NETWORK = re.compile(
    r"ENOTFOUND|ETIMEDOUT|ECONNRESET|EAI_AGAIN|ECONNREFUSED|socket hang up|HTTP 5\d\d"
)
_FRAME = re.compile(r"^\s+at .+[:(]", re.MULTILINE)
_WORD = re.compile(r"[A-Za-z@][\w@./:-]*")
_RUNNABLE = re.compile(r"\.[cm]?js$")
_ACTION_MAIN = re.compile(r"^\s+main:\s*['\"]?([^'\"\s#]+)", re.MULTILINE)
_DICT: TypeAdapter[dict[str, Any]] = TypeAdapter(dict[str, Any])


class Start(BaseModel):
    """What happened when the project's entry file was started without any input."""

    entry: str
    exit_code: int | None  # None: still running after START_SECONDS
    printed: bool
    output: str = ""


class Baseline(BaseModel):
    """What the old version could do; saved with the job, so any process can check against it."""

    passed: list[str] = Field(default_factory=list[str])
    left_out: dict[str, str] = Field(default_factory=dict[str, str])  # check -> why
    scripts: dict[str, str] = Field(default_factory=dict[str, str])  # the old text of each
    start: Start | None = None
    # At the last push: how the start differs (told: the agent has been asked about it once), the
    # tracked files the build changes, and why the checks could not run, if they could not.
    start_differs: str = ""
    told: bool = False
    rebuilt: list[str] = Field(default_factory=list[str])
    unverified: str = ""


@dataclass(frozen=True)
class Final:
    """The result of the check before a push."""

    failed: str  # "" when everything passed
    start_differs: str = ""
    rebuilt: tuple[str, ...] = ()


def scripts_of(manifest: str) -> dict[str, str]:
    try:
        found = _DICT.validate_json(manifest).get("scripts")
    except ValueError:
        return {}
    if not isinstance(found, dict):
        return {}
    items: dict[Any, Any] = found  # pyright: ignore[reportUnknownVariableType]
    return {str(k): v for k, v in items.items() if isinstance(v, str) and v.strip()}


def compiled_by(scripts: Mapping[str, str]) -> str:
    """The script run_tests already runs before the tests ("" for none)."""
    if "typecheck" in scripts:
        return "typecheck"
    build = scripts.get("build", "")
    return "build" if re.search(r"\btsc\b", build) and not _BUNDLER.search(build) else ""


def weakened(old: Mapping[str, str], new: Mapping[str, str]) -> str:
    """Why a check no longer checks: its script is gone, or nothing of the old command is left in
    it. Changing a script's arguments or adding to it is fine."""
    for name, before in old.items():
        now = new.get(name)
        if now is None:
            return f'the "{name}" script was removed from package.json'
        if now != before and not _tools(before) & _tools(now):
            return f'the "{name}" script no longer runs what it did ("{before}" is now "{now}")'
    return ""


_NOT_TOOLS = frozenset(
    ["npx", "npm", "run", "yarn", "pnpm", "node", "rimraf", "rm", "echo", "true", "exit"]
)


def _tools(script: str) -> set[str]:
    words = {m.group(0) for part in re.split(r"&&|\|\||;", script) for m in _WORD.finditer(part)}
    return (words - _NOT_TOOLS) or words


def entry_files(manifest: str, action: str) -> list[str]:
    """Files the project names to be started: a GitHub action's main, a command, the main entry."""
    found = [m.group(1) for m in _ACTION_MAIN.finditer(action)]
    try:
        data = _DICT.validate_json(manifest)
    except ValueError:
        data = {}
    command = data.get("bin")
    if isinstance(command, dict):
        found += [str(v) for v in command.values()][:1]  # pyright: ignore[reportUnknownVariableType, reportUnknownArgumentType]
    elif isinstance(command, str):
        found.append(command)
    if isinstance(data.get("main"), str):
        found.append(str(data["main"]))
    clean = [f.removeprefix("./") for f in found]
    return [
        f
        for f in dict.fromkeys(clean)
        if _RUNNABLE.search(f) and not f.startswith("/") and ".." not in f.split("/")
    ]


def difference(old: Start | None, new: Start | None) -> str:
    """How the entry file behaves differently now, or "" when it does not (or cannot be told)."""
    if old is None:
        return ""
    if new is None:
        return f"`{old.entry}` starts on the old version; it no longer exists after the build"
    if (old.exit_code, old.printed) == (new.exit_code, new.printed):
        return ""

    def said(s: Start) -> str:
        ended = "kept running" if s.exit_code is None else f"ended with exit code {s.exit_code}"
        return f"{ended} and printed {'something' if s.printed else 'nothing'}"

    named = f"`node {old.entry}`" + (f" (now `{new.entry}`)" if new.entry != old.entry else "")
    return f"{named}, started without input, {said(old)} on the old version; now it {said(new)}"


def readable(text: str) -> str:
    """A check's output without the stack frames that push the error itself out of view."""
    return "\n".join(ln for ln in text.splitlines() if ln.strip() and not _FRAME.match(ln))


def failures(found: list[tuple[str, Bounded]]) -> str:
    """The run_tests report when the tests pass and checks that used to pass do not. The first
    line is read by `run_progress`."""
    names = ", ".join(name for name, _ in found)
    many = len(found) != 1
    head = (
        f"FAILED: the tests pass, but {len(found)} check{'s' if many else ''} that passed before "
        f"the upgrade {'fail' if many else 'fails'} now: {names}"
    )
    room = max(500, 2_900 // max(1, len(found)))
    parts = [head]
    for name, run in found:
        ended = "did not finish in time" if run.timed_out else f"exit code {run.exit_code}"
        text = readable(run.output)
        if len(text) > room:
            text = text[: room * 2 // 3] + "\n[...]\n" + text[-room // 3 :]
        parts.append(f"--- npm run {name} ({ended})\n{text or '(no output)'}")
    return "\n".join(parts)


def run_script(h: SandboxHandle, name: str, cwd: str, heap: str) -> Bounded:
    """One of the project's own scripts; a failure that looks like the network gets a second try."""
    command = heap + ("npm test" if name == "test" else f"npm run -s {shlex.quote(name)}")

    def once() -> Bounded:
        return run_bounded(
            h, command, cwd=cwd, timeout_s=CHECK_TIMEOUT_S, head=HEAD_CHARS, tail=TAIL_CHARS
        )

    done = once()
    if done.exit_code != 0 and not done.timed_out and looks_like_network(done.output):
        done = once()
    return done


def looks_like_network(text: str) -> bool:
    return bool(_NETWORK.search(text))


def read_text(h: SandboxHandle, path: str) -> str:
    try:
        return h.read(path)
    except FileNotFoundError:
        return ""


def start(h: SandboxHandle, cwd: str, only: str | None = None) -> Start | None:
    """Start the project's entry file without input. `only`: the old version's entry, tried first
    in the new one, so the same thing is compared."""
    action = read_text(h, f"{cwd}/action.yml") or read_text(h, f"{cwd}/action.yaml")
    entries = entry_files(read_text(h, f"{cwd}/package.json"), action)
    if only in entries:
        entries = [only]
    for entry in entries:
        if h.run(f"test -f {shlex.quote(entry)}", cwd=cwd, timeout_s=30).exit_code != 0:
            continue
        run = run_bounded(
            h,
            f"node {shlex.quote(entry)}",
            cwd=cwd,
            timeout_s=START_SECONDS,
            head=300,
            tail=300,
        )
        return Start(
            entry=entry,
            exit_code=None if run.timed_out else run.exit_code,
            printed=bool(run.output),
            output=run.output[:400],
        )
    return None


def baseline(h: SandboxHandle, cwd: str, heap: str, alive: Callable[[], None]) -> Baseline:
    """Run the old version's own checks in its checkout (dependencies already installed)."""
    scripts = scripts_of(read_text(h, f"{cwd}/package.json"))
    found = Baseline(scripts={n: scripts[n] for n in (*SCRIPTS, "test") if n in scripts})
    for name in SCRIPTS:
        if name not in scripts:
            continue
        alive()
        run = run_script(h, name, cwd, heap)
        if run.exit_code == 0:
            found.passed.append(name)
        else:
            why = "did not finish in time" if run.timed_out else f"exit code {run.exit_code}"
            found.left_out[name] = why
    alive()
    found.start = start(h, cwd)
    return found


def summary(b: Baseline) -> str:
    """For the timeline."""
    out = "pass on the old version: " + (", ".join(b.passed) or "none")
    if b.left_out:
        out += "; left out: " + ", ".join(f"{n} ({why})" for n, why in b.left_out.items())
    if b.start:
        out += f"; starts {b.start.entry}"
    return out


def dump(b: Baseline) -> str:
    return json.dumps(b.model_dump(mode="json"))
