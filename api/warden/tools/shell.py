"""Commands the agent runs in its sandbox (D-66).

The agent could edit and run the tests, nothing else: asked to repair a build it had no way to run
it, and it could not try out what a changed package does (live runs, 2026-12-29). `run_command`
lets it look. It does not let it edit: after each command the repository is put back to what it was
before, so every change that is kept still goes through write_file and replace_in_file, where the
policy and the edit checks are. A scratch folder survives between commands and is never pushed.

The snapshot is a git tree built in an index of its own, so it also undoes deleted files, commits
and branch switches. It keeps the agent's work tidy; it is not a security boundary. What is pushed
comes from Warden's own record of written files, never from the sandbox's disk.
"""

import re
import shlex
from collections.abc import Callable
from dataclasses import dataclass

from warden.integrations.e2b_sandbox import CommandOutput, CommandTimeout, SandboxHandle

SCRATCH_DIR = ".warden-scratch"
COMMAND_TIMEOUT_S = 120
HEAD_CHARS = 1_100
TAIL_CHARS = 2_100
_ANSI = re.compile(r"\x1b\[[0-9;]*[A-Za-z]")

SNAPSHOT = f"""set -e
g=$(git rev-parse --absolute-git-dir); s="$g/warden"; mkdir -p "$s" "$g/info" {SCRATCH_DIR}
for p in node_modules {SCRATCH_DIR} .warden-probe; do
  grep -qxF "$p" "$g/info/exclude" 2>/dev/null || echo "$p" >> "$g/info/exclude"
done
cp "$g/HEAD" "$s/HEAD"; git rev-parse HEAD > "$s/rev"
cp "$g/index" "$s/index"
GIT_INDEX_FILE="$s/index" git add -A
GIT_INDEX_FILE="$s/index" git write-tree > "$s/tree"
git ls-files -oi --exclude-standard --directory > "$s/ignored"
(sha1sum node_modules/.package-lock.json 2>/dev/null || true) | cut -c1-40 > "$s/deps"
echo warden-snapshot"""

# Prints one `changed <path>` line per file it put back.
RESTORE = f"""set -e
g=$(git rev-parse --absolute-git-dir); s="$g/warden"; tree=$(cat "$s/tree")
rm -f "$g/index.lock" "$s/index.lock"
cp "$s/HEAD" "$g/HEAD"
[ "$(git rev-parse HEAD)" = "$(cat "$s/rev")" ] || git update-ref HEAD "$(cat "$s/rev")"
GIT_INDEX_FILE="$s/index" git add -A
now=$(GIT_INDEX_FILE="$s/index" git write-tree)
if [ "$now" != "$tree" ]; then
  git -c core.quotePath=false diff --name-only "$tree" "$now" | sed 's/^/changed /'
  GIT_INDEX_FILE="$s/index" git read-tree --reset -u "$tree"
fi
git reset -q
git -c core.quotePath=false ls-files -oi --exclude-standard --directory > "$s/ignored-now"
(grep -vxF -f "$s/ignored" "$s/ignored-now" || true) \\
  | (grep -vE '(^|/)(node_modules|{re.escape(SCRATCH_DIR)})/$' || true) \\
  | while IFS= read -r p; do rm -rf -- "$p"; done
if [ "$( (sha1sum node_modules/.package-lock.json 2>/dev/null || true) | cut -c1-40)" \\
     != "$(cat "$s/deps")" ]; then rm -f node_modules/.warden-lock; echo warden-deps; fi
echo warden-restored"""


class RestoreFailed(Exception):
    """The repository could not be put back; the caller starts a new sandbox from its records."""


@dataclass(frozen=True)
class Bounded:
    """A command that was given a time limit."""

    exit_code: int
    output: str
    timed_out: bool


@dataclass(frozen=True)
class Undone:
    paths: list[str]
    dependencies: bool  # the command changed node_modules


def run_bounded(
    h: SandboxHandle, command: str, *, cwd: str, timeout_s: int, head: int, tail: int
) -> Bounded:
    """Run a command with a time limit of its own, then stop whatever it left running (`timeout`
    makes itself a process group), and return the start and the end of its output."""
    script = (
        'export PATH="$PWD/node_modules/.bin:$PATH"; o=$(mktemp); '
        f'timeout -k 5 {timeout_s} bash -c {shlex.quote(command)} > "$o" 2>&1 < /dev/null & p=$!; '
        "wait $p; c=$?; kill -9 -- -$p 2>/dev/null; "
        'n=$(wc -c < "$o"); echo "$c"; '
        f'if [ "$n" -le {head + tail} ]; then cat "$o"; else head -c {head} "$o"; '
        f'echo; echo "[... $((n - {head + tail})) characters cut]"; tail -c {tail} "$o"; fi; '
        'rm -f "$o"'
    )
    out = h.run(script, cwd=cwd, timeout_s=timeout_s + 60)
    first, _, rest = out.stdout.partition("\n")
    code = int(first) if first.strip().isdigit() else out.exit_code or 1
    text = _ANSI.sub("", rest or out.stderr).strip()
    return Bounded(code, text, code in (124, 137))


def _git(h: SandboxHandle, script: str, cwd: str) -> CommandOutput:
    try:
        return h.run(script, cwd=cwd, timeout_s=90)
    except CommandTimeout as e:
        raise RestoreFailed(str(e)) from e


def snapshot(h: SandboxHandle, cwd: str) -> None:
    out = _git(h, SNAPSHOT, cwd)
    if out.exit_code != 0 or "warden-snapshot" not in out.stdout:
        raise RestoreFailed(f"snapshot failed: {out.stderr[-300:]}")


def restore(h: SandboxHandle, cwd: str) -> Undone:
    out = _git(h, RESTORE, cwd)
    lines = out.stdout.splitlines()
    if out.exit_code != 0 or "warden-restored" not in lines:
        raise RestoreFailed(f"restore failed: {out.stderr[-300:]}")
    return Undone(
        [ln.removeprefix("changed ") for ln in lines if ln.startswith("changed ")],
        "warden-deps" in lines,
    )


def leaving_no_trace[T](h: SandboxHandle, cwd: str, work: Callable[[], T]) -> tuple[T, Undone]:
    snapshot(h, cwd)
    try:
        result = work()
    except CommandTimeout:
        restore(h, cwd)
        raise
    return result, restore(h, cwd)


def report(command: str, done: Bounded, undone: Undone, timeout_s: int) -> str:
    """What the agent reads. The command comes first, so the job page shows it too."""
    shown = " ".join(command.split())
    lines = [f"$ {shown if len(shown) <= 300 else shown[:297] + '...'}"]
    if done.timed_out:
        lines.append(f"stopped after {timeout_s} s (exit code {done.exit_code})")
    else:
        lines.append(f"exit code {done.exit_code}")
    lines.append(done.output or "(no output)")
    if undone.paths:
        names = ", ".join(undone.paths[:6]) + (" and more" if len(undone.paths) > 6 else "")
        lines.append(
            f"(Put back after the command: {names}. To keep a change, make it with write_file or "
            "replace_in_file.)"
        )
    if undone.dependencies:
        lines.append(
            "(The command changed node_modules; run_tests reinstalls it. To add a package, put it "
            "in package.json.)"
        )
    return "\n".join(lines)
