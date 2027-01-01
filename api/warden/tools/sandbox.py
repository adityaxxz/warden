"""Workspace tools backed by an E2B sandbox (D-07): read_file, write_file, search_code, run_tests.

One sandbox per job holds a clone of the repo at the job's ref. Its ID lives in
`sandbox_sessions`, so a process that recovers the job reconnects to it. When the sandbox is gone
(idle timeout, the one-hour Hobby cap, a crash), the next call creates a new one: clone the same
ref again, then replay every file the agent wrote from `workspace_files`. Nothing is lost, and
nothing needs to be pushed to survive.

Side-effecting tools (git_push, open_pr, post_comment) are not run here: Warden performs them
through the GitHub API with the app token (Checkpoint 3.3), so no credential enters the sandbox.
The policy file is read from GitHub, never from the sandbox, because the sandbox runs the repo's
own npm scripts and so cannot be trusted to report its default branch honestly.
"""

import contextlib
import difflib
import hashlib
import json
import logging
import re
import shlex
from collections.abc import Callable
from dataclasses import dataclass
from typing import Literal, TypeVar

import httpx
from pydantic import BaseModel, TypeAdapter

from warden.config import Settings, get_settings
from warden.db import sandbox as db
from warden.integrations.e2b_sandbox import (
    CommandOutput,
    CommandTimeout,
    SandboxGone,
    SandboxHandle,
    SandboxProvider,
)
from warden.tools import checks, shell
from warden.tools.base import ToolError, ToolResult
from warden.tools.edit_checks import check_edit, silencing_message
from warden.tools.file_view import file_part
from warden.tools.kept import refusal, undone
from warden.tools.shell import Bounded
from warden.tools.specs import (
    ReadFileArgs,
    ReplaceInFileArgs,
    RunCommandArgs,
    SearchCodeArgs,
    WriteFileArgs,
)
from warden.upgrade import esm
from warden.upgrade.changes import CHANGES, ChangeFacts, parse_changes_facts
from warden.upgrade.imports import ENSURE_TS, RESOLVER, ImportFacts, parse_facts
from warden.upgrade.members import MEMBERS, parse_hints, render_hints, wanted
from warden.upgrade.snapshot import OUT_FILE, PROBE_DIR, RECORDER, RUN_COMMAND, RUNNER
from warden.upgrade.usage import USAGE, UsageFacts, parse_usage

log = logging.getLogger(__name__)
T = TypeVar("T")

REPO_DIR = "/home/user/repo"
OLD_DIR = "/home/user/old"  # D-40: the old version, checked out beside the repo
MAX_OLD_SOURCE_CHARS = 200_000
MAX_SEARCH_MATCHES = 20
MAX_DIFF_CHARS = 60_000
API_LOOKUP_CHARS = 3_500
# D-51 import resolver: written outside the repo, so it is never pushed
RESOLVE_SCRIPT = "/tmp/warden-resolve.cjs"  # noqa: S108 (a path in the sandbox)
# D-53 member hints, written outside the repo like the resolver
MEMBERS_SCRIPT = "/tmp/warden-members.cjs"  # noqa: S108
# D-58 usage map, same place
USAGE_SCRIPT = "/tmp/warden-usage.cjs"  # noqa: S108
# D-59 package changes, same place
CHANGES_SCRIPT = "/tmp/warden-changes.cjs"  # noqa: S108
# D-65 Jest setup for ES-module-only packages, same place
ESM_SCRIPT = "/tmp/warden-esm.cjs"  # noqa: S108


def _script_path(base: str, script: str) -> str:
    """Where an analysis script lives in the sandbox: its name plus a hash of its text. E2B
    refuses to overwrite a file in /tmp (live jira jobs, 2026-12-17: the first write of the
    member script worked, every later one was denied), so a script is written once per sandbox
    and never again; a changed script gets a new name."""
    digest = hashlib.sha256(script.encode()).hexdigest()[:12]
    return base.replace(".cjs", f"-{digest}.cjs")


def _run_script(
    h: SandboxHandle, base: str, script: str, arg: object, timeout_s: int
) -> CommandOutput:
    """Write the script unless it is already there, then run it with `arg` as JSON in argv.
    NODE_HEAP like the project's own checks: type-checking a whole project needs more than Node's
    default heap (live jira, 2026-12-17: out of memory at ~920 MB, so no hint ever appeared)."""
    path = _script_path(base, script)
    if h.run(f"test -f {path}", timeout_s=30).exit_code != 0:
        h.write(path, script)
    cmd = NODE_HEAP + f"node {path} {shlex.quote(json.dumps(arg))}"
    out = h.run(cmd, cwd=REPO_DIR, timeout_s=timeout_s)
    if out.exit_code != 0:  # best effort for the caller, but never silent
        log.warning(
            "analysis script failed",
            extra={"script": base, "exit_code": out.exit_code, "stderr": out.stderr[-600:]},
        )
    return out


_VERSIONS = TypeAdapter(dict[str, str])
_SEP = "@@WARDEN-LINE@@"
_IDENTIFIER = re.compile(r"[A-Za-z_$][\w$]{0,80}")
_PACKAGE = re.compile(r"(@[a-z0-9][\w.-]*/)?[a-z0-9][\w.-]*")
# Source files only: tests are evidence the agent may not edit, so they are never work items.
CODE_PATHSPEC = (
    "'*.ts' '*.tsx' '*.mts' '*.cts' '*.js' '*.jsx' '*.mjs' '*.cjs' "
    "':(exclude)test/**' ':(exclude)tests/**' ':(exclude)**/__tests__/**' "
    "':(exclude)**/*.test.*' ':(exclude)**/*.spec.*' ':(exclude)node_modules/**'"
)


def _type_dirs(package: str) -> list[str]:
    """Where a package's types live: its own folder and its DefinitelyTyped @types package."""
    if package.startswith("@types/"):
        return [package]
    types = "@types/" + package.lstrip("@").replace("/", "__")
    return [package, types]


WHOLE_DECLARATION_CHARS = 2_200  # of API_LOOKUP_CHARS; the matched lines keep the rest
_MATCH_AT = re.compile(r"^(.+?\.d\.ts):(\d+):(.*)$")


def declaration_end(lines: list[str], start: int) -> int:
    """Index of the last line of the declaration that begins at `start`: where its brackets are
    closed again and the statement ends. Type definitions are generated and regular, so counting
    brackets is enough; a miscount only shows too much or too little text."""
    depth = 0
    is_type = re.search(r"\btype\s+[\w$]+", lines[start]) is not None
    opened = False
    for i in range(start, len(lines)):
        for ch in lines[i]:
            if ch in "{([":
                depth, opened = depth + 1, opened or ch == "{"
            elif ch in "})]":
                depth -= 1
        if depth > 0:
            continue
        line = lines[i].rstrip()
        # `type A = {...} | {...};` closes a bracket several times before it ends
        if line.endswith(";") or (opened and not is_type):
            return i
        if i + 1 >= len(lines) or not lines[i + 1].strip():
            return i
    return len(lines) - 1


def _whole_declarations(h: SandboxHandle, name: str, matches: str) -> str:
    """D-62: the full text of the declarations of `name` that grep matched on one line. A type
    that ends in `= {` says nothing by itself, and the agent then guessed its fields."""
    declares = re.compile(
        rf"^\s*(?:export\s+)?(?:default\s+)?(?:declare\s+)?(?:abstract\s+)?"
        rf"(?:function|class|interface|type|enum|namespace)\s+{re.escape(name)}(?![\w$])"
    )
    out, room = "", WHOLE_DECLARATION_CHARS
    for match in matches.splitlines():
        at = _MATCH_AT.match(match)
        if at is None or not declares.match(at.group(3)) or room <= 0:
            continue
        path, start = f"node_modules/{at.group(1)}", int(at.group(2)) - 1
        try:
            lines = h.read(f"{REPO_DIR}/{path}").splitlines()
        except FileNotFoundError:
            continue
        end = declaration_end(lines, start) if start < len(lines) else start
        if end <= start:
            continue  # the matched line is the whole declaration
        last, size = start, 0
        while last <= end and size + len(lines[last]) < room:
            size += len(lines[last]) + 1
            last += 1
        room -= size
        out += f"\n\nIn full ({path}, lines {start + 1}-{end + 1}):\n" + "\n".join(
            lines[start:last]
        )
        if last <= end:
            out += f"\n[... cut: read_file {path} from start_line {last + 1} for the rest]"
    return out


# Test output is cut from the front: the summary and failures are at the end.
TEST_OUTPUT_TAIL_CHARS = 3_500
# run_tests compiles before it tests (D-47 amendment): the repo's `typecheck` script, else its
# `build` script when that is a plain TypeScript compile (calls tsc, no bundler or framework
# build), else nothing. Some projects' tests pass on code that no longer compiles (their CI
# catches it in the build), so `npm test` alone would call a broken upgrade working. Other builds
# are skipped: the sandbox has no secrets and a framework build may need them or run for minutes,
# which would keep a user's working upgrade from ever reaching a pull request.
# D-49: Node's default heap limit is about half the machine's memory, too small for large type
# libraries (compiling against jira.js 6 needs over 1 GB): allow three quarters of the memory.
NODE_HEAP = (
    """m=$(awk '/^MemTotal:/{print int($2/1024)}' /proc/meminfo 2>/dev/null); """
    """[ -n "$m" ] && export NODE_OPTIONS="--max-old-space-size=$((m * 3 / 4))"; """
)
TEST_COMMAND = NODE_HEAP + "npm test"
# Install once per dependency state: the marker holds a hash of package.json and the lockfile.
# D-48: after the agent edits package.json (a new or changed dependency), `npm ci` refuses the
# stale lockfile; `npm install` then brings the lockfile in line, and it is pushed with the fix
# for review in the PR. Any other install failure is reported as before.
LOCK_UPDATED = "package.json changed: Warden ran npm install, which updated package-lock.json"
_LOCK_HASH = "h() { cat package.json package-lock.json 2>/dev/null | sha1sum | cut -c1-40; }; "
INSTALL_SCRIPT = (
    _LOCK_HASH + """[ "$(cat node_modules/.warden-lock 2>/dev/null)" = "$(h)" ] && exit 0; """
    "if ! npm ci --no-audit --no-fund >/tmp/warden-install.log 2>&1; then "
    "if grep -q 'in sync' /tmp/warden-install.log; then "
    f"echo '{LOCK_UPDATED}'; npm install --no-audit --no-fund || exit 1; "
    "else cat /tmp/warden-install.log >&2; exit 1; fi; fi; "
    "h > node_modules/.warden-lock"
)
# npm ci installed the dependencies, then the project's own lifecycle script failed (a library's
# `prepare` that compiles it, like martian's): record the install as done, so later runs go on to
# the check and the tests, which show the same compile errors.
MARK_INSTALLED = _LOCK_HASH + "h > node_modules/.warden-lock"
CHECK_SCRIPT = NODE_HEAP + (
    """s=$(node -e 'const x=require("./package.json").scripts||{}, b=x.build||"";"""
    """const tsc=/\\btsc\\b/.test(b)&&"""
    """!/\\b(next|vite|webpack|rollup|esbuild|parcel|turbo|nx)\\b/.test(b);"""
    """process.stdout.write(x.typecheck?"typecheck":tsc?"build":"")') || exit 1; """
    """[ -z "$s" ] || npm run -s "$s\""""
)
# D-56: format the files the agent changed with the project's own formatters, before the check and
# the tests (held-out martian run 1, 2026-12-18: compiled, 32 of 32 tests, and lost on one Prettier
# line-wrap in `gts lint` that the model could not reflow). Only the project's installed tools and
# only when the project configures them (Prettier's own config lookup, ESLint's), so a project that
# does not use Prettier is never reformatted. ESLint fixes layout only (`--fix-type layout`):
# whitespace and formatting, never a code rewrite. The file list comes before this as `set -- ...`;
# the output names the tools that ran.
FORMAT_COMMAND = NODE_HEAP + (
    "p=node_modules/.bin/prettier; e=node_modules/.bin/eslint; "
    'if [ -x "$p" ] && "$p" --find-config-path "$1" >/dev/null 2>&1; then '
    '"$p" --write "$@" >/dev/null 2>&1; echo prettier; fi; '
    'if [ -x "$e" ] && "$e" --print-config "$1" >/dev/null 2>&1; then '
    '"$e" --fix --fix-type layout "$@" >/dev/null 2>&1; echo eslint; fi; true'
)
FORMAT_SUFFIXES = (".ts", ".tsx", ".mts", ".cts", ".js", ".jsx", ".mjs", ".cjs")
_GITHUB_URL = re.compile(r"^https://github\.com/([\w.-]+)/([\w.-]+?)(?:\.git)?$")
_REF = re.compile(r"^[\w./-]{1,255}$")
_ANSI = re.compile(r"\x1b\[[0-9;]*[A-Za-z]")
# The base image ships an older Node. Use the major version from the repo's `engines.node` (first
# number only, so nothing from the repo reaches the shell but digits), else DEFAULT_MAJOR, and
# install it with `n` (about 4 s) only when the image's Node is older.
NODE_SETUP = r"""js='const e=(require("./package.json").engines||{}).node||"";'
js="$js"'const m=String(e).match(/(\d+)/); console.log(m ? m[1] : "")'
req=$(node -e "$js" 2>/dev/null)
req=${req:-DEFAULT_MAJOR}
cur=$(node -p 'process.versions.node.split(".")[0]')
if [ "$cur" -lt "$req" ]; then
  sudo -n npx -y n "$req" >/tmp/warden-node.log 2>&1 \
    || { tail -5 /tmp/warden-node.log >&2; exit 1; }
fi
node -v"""


@dataclass(frozen=True)
class RepoSpec:
    """What to clone. Public GitHub repos only; validated so nothing odd reaches a shell."""

    clone_url: str
    ref: str
    default_branch: str

    def __post_init__(self) -> None:
        if not _GITHUB_URL.match(self.clone_url):
            raise ValueError(f"not a GitHub repo URL: {self.clone_url}")
        for name in ("ref", "default_branch"):
            value = getattr(self, name)
            if not _REF.match(value) or ".." in value or value.startswith(("-", "/")):
                raise ValueError(f"invalid {name}: {value!r}")

    @property
    def owner_repo(self) -> tuple[str, str]:
        m = _GITHUB_URL.match(self.clone_url)
        if m is None:  # unreachable: validated in __post_init__
            raise ValueError(self.clone_url)
        return m.group(1), m.group(2)


def safe_path(path: str) -> str:
    """Repo-relative path, or ToolError. No absolute paths, no `..`, no escaping the repo."""
    p = path.strip().replace("\\", "/")
    while p.startswith("./"):
        p = p[2:]
    parts = p.split("/")
    if not p or p.startswith("/") or any(part in ("", "..") for part in parts) or ":" in parts[0]:
        raise ToolError(f"invalid path {path!r}: use a path relative to the repo root")
    return p


def clone_command(repo: RepoSpec) -> str:
    """Fetch the job's ref and the default branch, nothing else. The agent can read the history
    (D-66), and other branches are not its business: on the practice forks they hold the
    maintainer's own fix of the same upgrade, which a live run found (2027-01-01)."""
    url, ref, base = (shlex.quote(x) for x in (repo.clone_url, repo.ref, repo.default_branch))
    return (
        f"git init --quiet {REPO_DIR} && cd {REPO_DIR} && git remote add -t {base} origin {url}"
        f" && git fetch --quiet --no-tags --filter=blob:none origin {ref}"
        f" +refs/heads/{base}:refs/remotes/origin/{base}"
        " && git checkout --quiet --detach FETCH_HEAD"
    )


@dataclass(frozen=True)
class CodemodRun:
    exit_code: int
    output: str
    files: dict[str, str]  # kept changes: path -> new content
    reverted: list[str]  # changed outside src/, put back


class SandboxBackend:
    def __init__(
        self,
        job_id: str,
        repo: RepoSpec,
        provider: SandboxProvider,
        *,
        settings: Settings | None = None,
        http: httpx.Client | None = None,
        edit_checks: bool = True,
        hint_packages: tuple[str, ...] = (),
        format_changes: bool = False,
        keep: dict[str, str] | None = None,
        commands: bool = False,
        done_check: Callable[[], checks.Baseline | None] | None = None,
    ) -> None:
        self.job_id = job_id
        # D-66: run_command, and what the old version's own checks said (Warden-arm upgrade jobs)
        self.commands = commands
        self.done_check = done_check
        self._final: tuple[str, checks.Final] | None = None  # the last check, by files
        # D-56: format the agent's changes with the project's own tools before each run_tests
        # (Warden-arm upgrade jobs only; the plain arm of the eval stays as it was, D-46)
        self.format_changes = format_changes
        # D-36 checks on edits; off for the plain-agent arm of the upgrade eval (D-46)
        self.edit_checks = edit_checks
        # D-53: the upgraded packages; a failing compile then gets member and name hints. Empty
        # (no hints) outside Warden-arm upgrade jobs.
        self.hint_packages = hint_packages
        self._esm_done = False  # D-65: the setup did not help or cannot be made: say so once
        # D-64: {upgraded package: its new version}; an edit may not take it back below that
        self.keep = keep or {}
        self.repo = repo
        self._provider = provider
        self._settings = settings or get_settings()
        self._http = http
        self._handle: SandboxHandle | None = None
        self._session_id: int | None = None

    # --- ToolBackend ------------------------------------------------------------------------

    def execute(self, name: str, args: BaseModel, idempotency_key: str | None) -> ToolResult:
        handlers: dict[str, Callable[[], str]] = {
            "read_file": lambda: self._show_file(ReadFileArgs.model_validate(args.model_dump())),
            "write_file": lambda: self._write_file(WriteFileArgs.model_validate(args.model_dump())),
            "replace_in_file": lambda: self._replace_in_file(
                ReplaceInFileArgs.model_validate(args.model_dump())
            ),
            "search_code": lambda: self._search_code(
                SearchCodeArgs.model_validate(args.model_dump())
            ),
            "run_tests": self._run_tests,
        }
        if self.commands:
            handlers["run_command"] = lambda: self._run_command(
                RunCommandArgs.model_validate(args.model_dump())
            )
        handler = handlers.get(name)
        if handler is None:
            return ToolResult(
                ok=False, output=f"{name} is not available in the sandbox (handled by Warden)"
            )
        try:
            return ToolResult(ok=True, output=handler())
        except ToolError as e:
            return ToolResult(ok=False, output=str(e))

    def policy_text(self) -> str | None:
        """`.warden/policy.yaml` on the default branch, fetched from GitHub (public repos)."""
        owner, name = self.repo.owner_repo
        url = (
            f"https://raw.githubusercontent.com/{owner}/{name}/"
            f"{self.repo.default_branch}/.warden/policy.yaml"
        )
        client = self._http or httpx.Client(timeout=15)
        try:
            r = client.get(url)
        finally:
            if self._http is None:
                client.close()
        if r.status_code == 404:
            return None
        r.raise_for_status()
        return r.text

    def changed_files(self) -> list[str]:
        return sorted(db.workspace_files(self.job_id))

    def close(self) -> None:
        """Kill the sandbox and close its session (job finished). Safe to call twice."""
        session = db.active_session(self.job_id)
        if session is None:
            return
        handle = self._handle
        if handle is None:
            try:
                handle = self._provider.connect(session.sandbox_id, timeout_s=60)
            except SandboxGone:
                handle = None
        if handle is not None:
            handle.kill()
        db.end_session(session.id, "finished", self._settings)
        self._handle, self._session_id = None, None
        log.info("sandbox closed", extra={"sandbox_id": session.sandbox_id})

    # --- sandbox lifecycle ------------------------------------------------------------------

    def _sandbox(self) -> SandboxHandle:
        cap = self._settings.sandbox_job_max_s
        if db.sandbox_usage(self._settings, self.job_id).seconds >= cap:
            # D-32: one job cannot drain the one-time E2B credit.
            raise ToolError(
                f"This job has used its sandbox time ({cap // 60} minutes); sandbox tools are "
                "off for the rest of it. Finish with what you have."
            )
        if self._handle is not None:
            return self._handle
        session = db.active_session(self.job_id)
        if session is not None:
            try:
                self._handle = self._provider.connect(
                    session.sandbox_id, timeout_s=self._settings.sandbox_idle_timeout_s
                )
                self._session_id = session.id
                return self._handle
            except SandboxGone:
                db.end_session(session.id, "expired", self._settings)
                log.info("sandbox expired", extra={"sandbox_id": session.sandbox_id})
        return self._create()

    def _create(self) -> SandboxHandle:
        s = self._settings
        handle = self._provider.create(
            timeout_s=s.sandbox_idle_timeout_s, metadata={"job_id": self.job_id}
        )
        self._session_id = db.start_session(
            job_id=self.job_id,
            sandbox_id=handle.sandbox_id,
            repo_url=self.repo.clone_url,
            ref=self.repo.ref,
            default_branch=self.repo.default_branch,
            vcpu=s.sandbox_vcpu,
            ram_mib=s.sandbox_ram_mib,
        )
        out = handle.run(
            clone_command(self.repo),
            timeout_s=s.sandbox_clone_timeout_s,
        )
        if out.exit_code != 0:
            self._abandon(handle)
            raise ToolError(f"could not clone {self.repo.clone_url}@{self.repo.ref}: {out.stderr}")
        node = handle.run(
            NODE_SETUP.replace("DEFAULT_MAJOR", str(s.sandbox_node_major)),
            cwd=REPO_DIR,
            timeout_s=s.sandbox_clone_timeout_s,
        )
        if node.exit_code != 0:
            self._abandon(handle)
            raise ToolError(f"could not set up Node.js: {node.stderr or node.stdout}")
        replayed = db.workspace_files(self.job_id)
        for path, content in replayed.items():
            handle.write(f"{REPO_DIR}/{path}", content)
        self._handle = handle
        log.info(
            "sandbox created",
            extra={"sandbox_id": handle.sandbox_id, "replayed_files": len(replayed)},
        )
        return handle

    def _abandon(self, handle: SandboxHandle) -> None:
        handle.kill()
        if self._session_id is not None:
            db.end_session(self._session_id, "failed", self._settings)
        self._handle, self._session_id = None, None

    def _call(self, fn: Callable[[SandboxHandle], T]) -> T:
        """Run against the sandbox; if it turns out to be gone, recreate it once and retry."""
        for attempt in (1, 2):
            handle = self._sandbox()
            try:
                result = fn(handle)
            except SandboxGone:
                if self._session_id is not None:
                    db.end_session(self._session_id, "expired", self._settings)
                self._handle, self._session_id = None, None
                if attempt == 2:
                    raise
                continue
            except shell.RestoreFailed as e:  # D-66: a new sandbox gets the saved files again
                log.warning("sandbox could not be put back", extra={"error": str(e)[:300]})
                self._abandon(handle)
                if attempt == 2:
                    raise ToolError(
                        "this damaged the repository in the sandbox beyond repair, twice; it was "
                        "set up again from your saved files. Do it another way."
                    ) from e
                continue
            self._after_call(handle)
            return result
        raise AssertionError("unreachable")

    def _after_call(self, handle: SandboxHandle) -> None:
        if self._session_id is not None:
            db.touch_session(self._session_id)
        with contextlib.suppress(SandboxGone):  # noticed and handled on the next call
            handle.keep_alive(self._settings.sandbox_idle_timeout_s)

    # --- tools ------------------------------------------------------------------------------

    def _show_file(self, a: ReadFileArgs) -> str:
        """The read_file tool: a short file whole, else the lines asked for that fit one result."""
        text = self._read_file(a)
        return file_part(text, a, self._settings.agent_tool_output_chars)

    def _read_file(self, a: ReadFileArgs) -> str:
        path = safe_path(a.path)

        def read(h: SandboxHandle) -> str:
            full = f"{REPO_DIR}/{path}"
            try:
                return h.read(full)
            except FileNotFoundError:
                # D-60: a recreated sandbox (a long wait for a person) has no packages installed
                if not path.startswith("node_modules/") or self._ready(h).exit_code != 0:
                    raise ToolError(f"no such file: {path}") from None
            try:
                return h.read(full)
            except FileNotFoundError:
                raise ToolError(f"no such file: {path}") from None

        return self._call(read)

    def _write_file(self, a: WriteFileArgs) -> str:
        path = safe_path(a.path)
        try:
            current = self._read_file(ReadFileArgs(path=path))
        except ToolError:
            current = ""  # a new file
        if not a.content.strip() and self._remove_own(path):
            return f"removed {path} (this job had created it)"
        self._refuse_undoing(path, current, a.content)
        if self.edit_checks and (why := check_edit(path, current, a.content)):
            raise ToolError(silencing_message(path, why))
        self._call(lambda h: h.write(f"{REPO_DIR}/{path}", a.content))
        db.save_workspace_file(self.job_id, path, a.content)
        return f"wrote {len(a.content)} characters to {path}"

    def _replace_in_file(self, a: ReplaceInFileArgs) -> str:
        path = safe_path(a.path)
        if not a.old_text:
            raise ToolError("old_text must not be empty")
        current = self._read_file(ReadFileArgs(path=path))
        count = current.count(a.old_text)
        if count == 0:
            raise ToolError(f"old_text not found in {path}. {closest_lines(current, a.old_text)}")
        if count > 1:
            raise ToolError(
                f"old_text appears {count} times in {path}; include more surrounding lines so it "
                "is unique"
            )
        updated = current.replace(a.old_text, a.new_text, 1)
        if not updated.strip() and self._remove_own(path):
            return f"removed {path} (this job had created it)"
        self._refuse_undoing(path, current, updated)
        if self.edit_checks and (why := check_edit(path, current, updated)):
            raise ToolError(silencing_message(path, why))
        self._call(lambda h: h.write(f"{REPO_DIR}/{path}", updated))
        db.save_workspace_file(self.job_id, path, updated)
        return f"replaced 1 occurrence in {path} ({len(current)} -> {len(updated)} characters)"

    def _refuse_undoing(self, path: str, current: str, updated: str) -> None:
        if back := undone(path, current, updated, self.keep):
            raise ToolError(refusal(back, f"edit to {path} rejected"))

    def _remove_own(self, path: str) -> bool:
        """D-64: writing nothing into a file this job created removes it. The agent tried exactly
        that with a second test configuration it no longer wanted, and the empty file kept the
        test runner from starting. A file of the repository is emptied, as asked."""
        if path not in db.workspace_files(self.job_id):
            return False
        q = shlex.quote(path)

        def run(h: SandboxHandle) -> bool:
            tracked = h.run(f"git ls-files --error-unmatch -- {q}", cwd=REPO_DIR, timeout_s=30)
            if tracked.exit_code == 0:
                return False
            h.run(f"rm -f -- {q}", cwd=REPO_DIR, timeout_s=30)
            return True

        if not self._call(run):
            return False
        db.forget_workspace_file(self.job_id, path)
        return True

    def _search_code(self, a: SearchCodeArgs) -> str:
        if not a.query.strip():
            raise ToolError("query must not be empty")
        # Tracked files only (so node_modules is skipped); fixed string, not a regex.
        cmd = f"git grep -n -I -F -e {shlex.quote(a.query)} -- . | head -n 200"
        out = self._call(lambda h: h.run(cmd, cwd=REPO_DIR, timeout_s=30))
        hits = [line for line in out.stdout.splitlines() if line.strip()]
        if not hits:
            return self._search_types(a.query)
        shown = hits[:MAX_SEARCH_MATCHES]
        more = "\n... more matches" if len(hits) > MAX_SEARCH_MATCHES else ""
        return "\n".join(shown) + more

    def _search_types(self, query: str) -> str:
        """D-62: nothing in the project itself. A bare "no matches" read as "does not exist" when
        the text was in the upgraded package, so look in its type definitions and say what was
        searched. Only on jobs that know their upgraded packages (not the plain arm)."""
        if not self.hint_packages:
            return "no matches"
        packages = ", ".join(self.hint_packages)
        dirs = [d for p in self.hint_packages if _PACKAGE.fullmatch(p) for d in _type_dirs(p)]
        cmd = (
            f"cd node_modules && grep -rnF --include='*.d.ts' -e {shlex.quote(query)} -- "
            f"{' '.join(shlex.quote(d) for d in dirs)} 2>/dev/null | head -n {MAX_SEARCH_MATCHES}"
        )
        out = self._call(lambda h: h.run(cmd, cwd=REPO_DIR, timeout_s=30))
        hits = [f"node_modules/{ln[:220]}" for ln in out.stdout.splitlines() if ln.strip()]
        if not hits:
            return (
                f"no matches in this repository's own files or in the type definitions of "
                f"{packages}. Other files in node_modules are not searched: read_file opens them."
            )
        return (
            f"no matches in this repository's own files. In the installed type definitions of "
            f"{packages}:\n" + "\n".join(hits)
        )

    def _install(self, h: SandboxHandle) -> CommandOutput:
        return h.run(
            INSTALL_SCRIPT, cwd=REPO_DIR, timeout_s=self._settings.sandbox_install_timeout_s
        )

    def _ready(self, h: SandboxHandle) -> CommandOutput:
        """The install, for lookups: the packages are there when only the project's own build in
        `npm ci` failed (D-50). After a long wait the sandbox is new, and every lookup then said
        "dependencies did not install" on such a project (D-64)."""
        dep = self._install(h)
        if dep.exit_code == 0 or not own_compile_errors(dep.stdout + "\n" + dep.stderr):
            return dep
        h.run(MARK_INSTALLED, cwd=REPO_DIR, timeout_s=30)
        return CommandOutput(0, dep.stdout, dep.stderr)

    def _run_tests(self) -> str:
        s = self._settings

        def run(h: SandboxHandle) -> str:
            try:
                dep = self._install(h)
                formatted = self._format(h) if self.format_changes else ""
                if dep.exit_code != 0:
                    log_text = dep.stdout + "\n" + dep.stderr
                    if not own_compile_errors(log_text):
                        return "FAILED: installing dependencies failed\n" + output_tail(log_text)
                    # The project's own compile, run by npm ci (held-out martian, 2026-12-18:
                    # every run_tests said "installing dependencies failed", so the errors were
                    # buried and the step budget never saw progress). Report it as what it is.
                    h.run(MARK_INSTALLED, cwd=REPO_DIR, timeout_s=30)
                    report = failure_report(log_text)
                    return (
                        f"FAILED: the project does not compile (npm ci runs its build in a "
                        f"lifecycle script such as `prepare`, exit code {dep.exit_code}); the "
                        "tests were not run\n" + report + self._member_hints(h, report) + formatted
                    )
                note = formatted
                if LOCK_UPDATED in dep.stdout:
                    # D-48: record the regenerated lockfile like an agent write, so git_push sends
                    # it with package.json and a recreated sandbox replays it.
                    lock = h.read(f"{REPO_DIR}/package-lock.json")
                    db.save_workspace_file(self.job_id, "package-lock.json", lock)
                    # Appended, never prepended: callers check that the output starts with PASSED.
                    note += f"\n({LOCK_UPDATED}; it is pushed with your fix.)"
                check = h.run(CHECK_SCRIPT, cwd=REPO_DIR, timeout_s=s.sandbox_test_timeout_s)
                if check.exit_code != 0:
                    report = failure_report(check.stdout + "\n" + check.stderr)
                    return (
                        f"FAILED: the project does not compile (its typecheck/build script, exit "
                        f"code {check.exit_code}); the tests were not run\n"
                        + report
                        + self._member_hints(h, report)
                        + note
                    )
                test = h.run(TEST_COMMAND, cwd=REPO_DIR, timeout_s=s.sandbox_test_timeout_s)
                if test.exit_code != 0:
                    test, esm_note = self._load_esm(h, test)
                    note = esm_note + note
            except CommandTimeout as e:
                return f"FAILED: {e}"
            if test.exit_code == 0:
                failed, ran = self._later_checks(h)
                if failed:
                    return checks.failures(failed) + esm.lint_note(failed) + note
                if ran:
                    note += f"\n(Also passing, as before the upgrade: {', '.join(ran)}.)"
                return "PASSED\n" + output_tail(test.stdout + "\n" + test.stderr) + note
            # long instructions (D-65) must survive the cut of a tool result
            room = 1_000 if len(note) > 1_500 else 3_000
            return f"FAILED (exit code {test.exit_code})\n{failure_report(_both(test), room)}{note}"

        return self._call(run)

    # --- D-66: commands and the done check ------------------------------------------------------

    def _run_command(self, a: RunCommandArgs) -> str:
        command = a.command.strip()
        if not command:
            raise ToolError("command must not be empty")

        def run(h: SandboxHandle) -> str:
            dep = self._ready(h)
            done, undone = shell.leaving_no_trace(
                h,
                REPO_DIR,
                lambda: shell.run_bounded(
                    h,
                    NODE_HEAP + command,
                    cwd=REPO_DIR,
                    timeout_s=shell.COMMAND_TIMEOUT_S,
                    head=shell.HEAD_CHARS,
                    tail=shell.TAIL_CHARS,
                ),
            )
            text = shell.report(command, done, undone, shell.COMMAND_TIMEOUT_S)
            if dep.exit_code != 0:
                text += "\n(The dependencies are not installed: run_tests shows why.)"
            return text

        try:
            return self._call(run)
        except CommandTimeout as e:
            raise ToolError(str(e)) from e

    def _later_checks(self, h: SandboxHandle) -> tuple[list[tuple[str, Bounded]], list[str]]:
        """The old version's passing checks that run_tests has not run yet: (failed, all run)."""
        base = self.done_check() if self.done_check else None
        if base is None:
            return [], []
        manifest = checks.read_text(h, f"{REPO_DIR}/package.json")
        already = checks.compiled_by(checks.scripts_of(manifest))
        names = [n for n in base.passed if n != already]
        if not names:
            return [], []

        def work() -> list[tuple[str, Bounded]]:
            runs: list[tuple[str, Bounded]] = []
            for name in names:
                h.keep_alive(self._settings.sandbox_idle_timeout_s)
                runs.append((name, checks.run_script(h, name, REPO_DIR, NODE_HEAP)))
            return runs

        runs, _ = shell.leaving_no_trace(h, REPO_DIR, work)
        return [(n, r) for n, r in runs if r.exit_code != 0], names

    def baseline(self) -> checks.Baseline:
        """What the old version's own checks say, in its checkout (made here if it is not there)."""
        there = self._call(
            lambda h: h.run(f"test -d {OLD_DIR}/node_modules", timeout_s=30).exit_code == 0
        )
        if not there:
            self.prepare_old()
        idle = self._settings.sandbox_idle_timeout_s
        return self._call(
            lambda h: checks.baseline(h, OLD_DIR, NODE_HEAP, lambda: h.keep_alive(idle))
        )

    def final_check(self, base: checks.Baseline) -> checks.Final:
        """Before a push: the required checks and the tests, in a clean checkout of exactly the
        files to be pushed, installed from the lockfile."""
        files = db.workspace_files(self.job_id)
        key = hashlib.sha256(json.dumps(files, sort_keys=True).encode()).hexdigest()
        if self._final is None or self._final[0] != key:
            self._final = (key, self._call(lambda h: self._check_clean(h, files, base)))
        return self._final[1]

    def _check_clean(
        self, h: SandboxHandle, files: dict[str, str], base: checks.Baseline
    ) -> checks.Final:
        s, where = self._settings, checks.CHECK_DIR
        remove = f"rm -rf {where} && git worktree prune"
        out = h.run(
            f"{remove} && git worktree add --quiet --detach {where} HEAD",
            cwd=REPO_DIR,
            timeout_s=s.sandbox_clone_timeout_s,
        )
        if out.exit_code != 0:
            raise ToolError("clean checkout failed: " + output_tail(out.stderr)[-300:])
        try:
            for path, content in files.items():
                h.write(f"{where}/{path}", content)
            return self._run_clean(h, files, base)
        finally:
            with contextlib.suppress(CommandTimeout, SandboxGone):
                h.run(remove, cwd=REPO_DIR, timeout_s=60)

    def _run_clean(
        self, h: SandboxHandle, files: dict[str, str], base: checks.Baseline
    ) -> checks.Final:
        s, where = self._settings, checks.CHECK_DIR
        now = checks.scripts_of(checks.read_text(h, f"{where}/package.json"))
        if why := checks.weakened(base.scripts, now):
            return checks.Final(f"{why}. Put the check back and make it pass.")
        for last in (False, True):
            install = shell.run_bounded(
                h,
                "npm ci --no-audit --no-fund",
                cwd=where,
                timeout_s=s.sandbox_install_timeout_s,
                head=checks.HEAD_CHARS,
                tail=checks.TAIL_CHARS,
            )
            if install.exit_code == 0:
                break
            if "in sync" in install.output:
                return checks.Final(
                    "package.json and package-lock.json do not match. Call run_tests: it updates "
                    "the lockfile."
                )
            if last or not checks.looks_like_network(install.output):
                return checks.Final("npm ci fails:\n" + failure_report(install.output))
        required = [n for n in checks.SCRIPTS if n in base.passed]
        order = [n for n in required if n != "build"] + ["test"]
        rebuilt: list[str] = []
        for name in [*order, *(n for n in required if n == "build")]:
            h.keep_alive(s.sandbox_idle_timeout_s)
            tracked = "git status --porcelain --untracked-files=no"
            before = _porcelain_paths(h.run(tracked, cwd=where, timeout_s=30).stdout)
            run = checks.run_script(h, name, where, NODE_HEAP)
            if run.exit_code != 0 and name == "test":  # a flaky test does not stop a push
                run = checks.run_script(h, name, where, NODE_HEAP)
            if run.exit_code != 0:
                what = "npm test" if name == "test" else f"npm run {name}"
                ended = "did not finish" if run.timed_out else f"exit code {run.exit_code}"
                text = failure_report(checks.readable(run.output), 2_500)
                return checks.Final(f"`{what}` fails ({ended}):\n{text[-3_000:]}")
            if name == "build":
                after = _porcelain_paths(h.run(tracked, cwd=where, timeout_s=30).stdout)
                rebuilt = sorted(p for p in after if p not in before and p not in files)
        new = checks.start(h, where, base.start.entry) if base.start else None
        return checks.Final("", checks.difference(base.start, new), tuple(rebuilt))

    def _format(self, h: SandboxHandle) -> str:
        """D-56: run the project's own formatters over the code files this job changed and record
        what they rewrote like an agent write (pushed, replayed after a recreated sandbox). Returns
        a note for the run_tests output, empty when nothing changed. Best effort: a project without
        a configured formatter, or a formatter that fails, leaves every file as it was."""
        mine = db.workspace_files(self.job_id)
        files = sorted(p for p in mine if p.endswith(FORMAT_SUFFIXES))
        if not files:
            return ""
        cmd = "set -- " + " ".join(shlex.quote(p) for p in files) + "; " + FORMAT_COMMAND
        try:
            out = h.run(cmd, cwd=REPO_DIR, timeout_s=120)
        except CommandTimeout:
            log.warning("formatting timed out", extra={"files": len(files)})
            return ""
        tools = [t for t in out.stdout.split() if t in ("prettier", "eslint")]
        if not tools:
            return ""
        changed: list[str] = []
        for path in files:
            try:
                now = h.read(f"{REPO_DIR}/{path}")
            except FileNotFoundError:
                continue
            if now != mine[path]:
                db.save_workspace_file(self.job_id, path, now)
                changed.append(path)
        if not changed:
            return ""
        log.info("formatted the agent's changes", extra={"tools": tools, "files": changed})
        names = " and ".join("Prettier" if t == "prettier" else "ESLint" for t in tools)
        # Appended, never prepended: callers check that the output starts with PASSED.
        return (
            f"\n(Warden formatted {len(changed)} file(s) you changed with the project's {names}: "
            f"{', '.join(changed)}. Read a file again before you edit it: its lines may move.)"
        )

    def _load_esm(self, h: SandboxHandle, test: CommandOutput) -> tuple[CommandOutput, str]:
        """D-65: when Jest fails because an upgraded package, or one behind it, is an ES module
        only, set Jest up for the whole chain and run the tests again. Returns the run that counts
        and a note. The change stays, recorded like an agent write, only if those packages load
        after it; otherwise every file goes back. Best effort: a failure leaves the first run."""
        if not self.hint_packages or self._esm_done or not esm.cannot_load(_both(test)):
            return test, ""
        helpers = {esm.RESOLVER_FILE: esm.RESOLVER, esm.TRANSFORM_FILE: esm.TRANSFORM}
        if any(p in db.workspace_files(self.job_id) for p in helpers):
            return test, ""
        before: dict[str, str | None] = {}
        try:
            arg = {
                "packages": list(self.hint_packages),
                "resolver": esm.RESOLVER_FILE,
                "transform": esm.TRANSFORM_FILE,
            }
            out = _run_script(h, ESM_SCRIPT, esm.SETUP, arg, 180)
            if out.exit_code != 0:
                return test, ""
            setup = esm.parse_setup(out.stdout)
            broken = esm.chain_errors(_both(test), setup.packages)
            if not broken:
                return test, ""  # something else is missing
            if not setup.files:
                self._esm_done = True
                log.info("jest setup", extra={"result": esm.summary(setup, False)})
                return test, esm.advice_note(setup) if setup.lines else ""
            files = {safe_path(p): c for p, c in setup.files.items()} | helpers
            for path in files:
                try:
                    before[path] = h.read(f"{REPO_DIR}/{path}")
                except FileNotFoundError:
                    before[path] = None
            for path, content in files.items():
                h.write(f"{REPO_DIR}/{path}", content)
            again = h.run(
                TEST_COMMAND, cwd=REPO_DIR, timeout_s=self._settings.sandbox_test_timeout_s
            )
            worked = not broken & esm.chain_errors(_both(again), setup.packages)
            log.info("jest setup", extra={"result": esm.summary(setup, worked)})
            if worked:
                for path, content in files.items():
                    db.save_workspace_file(self.job_id, path, content)
                return again, esm.applied_note(setup)
        except Exception:  # it helps; it never fails run_tests
            log.warning("jest setup failed", exc_info=True)
        self._esm_done = True
        for path, content in before.items():
            if content is None:
                h.run(f"rm -f -- {shlex.quote(path)}", cwd=REPO_DIR, timeout_s=30)
            else:
                h.write(f"{REPO_DIR}/{path}", content)
        return test, ""

    def _member_hints(self, h: SandboxHandle, report: str) -> str:
        """D-53: for missing members and names in a failing compile, the names the new types
        really have. Best effort: any failure leaves the report as it was."""
        if not self.hint_packages or not wanted(report):
            return ""
        try:
            h.run(ENSURE_TS, cwd=REPO_DIR, timeout_s=180)
            out = _run_script(h, MEMBERS_SCRIPT, MEMBERS, list(self.hint_packages), 180)
            if out.exit_code != 0:
                return ""
            return render_hints(parse_hints(out.stdout))
        except Exception:  # hints help; they never fail run_tests
            log.warning("member hints failed", exc_info=True)
            return ""

    # --- D-30: read-only views for the work order and api_lookup ------------------------------

    def source_lines(self, refs: list[tuple[str, int]]) -> list[str]:
        """The text of each (path, line), "" where a path is unsafe or the line does not exist."""
        parts: list[str] = []
        for path, line in refs:
            try:
                parts.append(f"sed -n '{int(line)}p' {shlex.quote(safe_path(path))}")
            except ToolError:
                parts.append("true")
        if not parts:
            return []
        cmd = f"; echo {_SEP}; ".join(f"{{ {p}; }} 2>/dev/null" for p in parts)
        out = self._call(lambda h: h.run(cmd, cwd=REPO_DIR, timeout_s=30)).stdout
        chunks = [c.strip("\n") for c in out.split(_SEP)]
        return [(chunks[i] if i < len(chunks) else "").split("\n")[0] for i in range(len(refs))]

    def src_diff(self, prefix: str = "src") -> str:
        """`git diff -U0` of the working tree under `prefix`: after the codemod and before the
        agent, exactly what the codemod rewrote (D-36)."""
        cmd = f"git diff -U0 --no-color -- {shlex.quote(prefix)} | head -c {MAX_DIFF_CHARS}"
        return self._call(lambda h: h.run(cmd, cwd=REPO_DIR, timeout_s=30)).stdout

    def grep_code(self, pattern: str) -> list[str]:
        """`path:line:text` for tracked source lines matching an extended regex (tests excluded)."""
        cmd = f"git grep -n -I -E -e {shlex.quote(pattern)} -- {CODE_PATHSPEC} | head -n 400"
        out = self._call(lambda h: h.run(cmd, cwd=REPO_DIR, timeout_s=30))
        return [ln for ln in out.stdout.splitlines() if ln.strip()]

    def api_lookup(self, name: str, packages: list[str]) -> str:
        """Declarations of `name` in the installed type definitions of the upgraded packages."""
        if not _IDENTIFIER.fullmatch(name):
            raise ToolError("name must be one identifier, such as deepPartial or ZodObject")
        dirs = [d for p in packages if _PACKAGE.fullmatch(p) for d in _type_dirs(p)]
        if not dirs:
            raise ToolError("no upgraded package to look in")
        n = re.escape(name)
        rx = (
            f"(^|[^[:alnum:]_$]){n}[[:space:]]*[(<:?]|"
            f"(function|class|interface|type|const|let|var|declare|enum|namespace)[[:space:]]+"
            f"{n}([^[:alnum:]_$]|$)"
        )
        cmd = (
            f"cd node_modules && grep -rnE -B2 --include='*.d.ts' -e {shlex.quote(rx)} -- "
            f"{' '.join(shlex.quote(d) for d in dirs)} 2>/dev/null | head -n 80"
        )

        def run(h: SandboxHandle) -> tuple[str, str]:
            dep = self._ready(h)
            if dep.exit_code != 0:
                return "dependencies did not install: " + output_tail(dep.stderr), ""
            matches = h.run(cmd, cwd=REPO_DIR, timeout_s=60).stdout
            return matches, _whole_declarations(h, name, matches)

        matches, whole = self._call(run)
        found = [ln[:220] for ln in matches.splitlines() if ln.strip()]
        if not found:
            return (
                f"no declaration of {name} in the type definitions of {', '.join(packages)}: it "
                "may be removed in this version. Check read_guide, or search for the new name."
            )
        text = "\n".join(found)
        room = API_LOOKUP_CHARS - len(whole)
        if len(text) > room:
            text = text[:room].rsplit("\n", 1)[0] + "\n[... more matches cut]"
        return (
            f"Declarations of {name} in the installed type definitions (node_modules; lines with "
            f"'-' are context above a match):\n{text}{whole}"
        )

    def import_facts(self, requests: list[tuple[str, list[str]]]) -> ImportFacts:
        """D-51: the project's dependencies, and for each (import path, names) the installed
        package's entry points and which of them export each name (the project's own TypeScript
        compiler reads them; see `warden.upgrade.imports.RESOLVER`)."""

        def run(h: SandboxHandle) -> ImportFacts:
            dep = self._ready(h)
            if dep.exit_code != 0:
                raise ToolError("dependencies did not install: " + output_tail(dep.stderr)[-300:])
            h.run(ENSURE_TS, cwd=REPO_DIR, timeout_s=180)  # a TS with the JS API
            out = _run_script(h, RESOLVE_SCRIPT, RESOLVER, requests, 120)
            if out.exit_code != 0:
                raise ToolError("the import resolver failed: " + output_tail(out.stderr)[-300:])
            return parse_facts(out.stdout)

        return self._call(run)

    def installed_versions(self, packages: list[str]) -> dict[str, str]:
        """{package: version} for those of `packages` that sit in the project's node_modules."""
        names = [p for p in packages if _PACKAGE.fullmatch(p)]
        if not names:
            return {}
        script = (
            "const o={};for(const n of process.argv.slice(1)){try{o[n]=JSON.parse(require('fs')"
            ".readFileSync('node_modules/'+n+'/package.json','utf8')).version||''}catch(e){}}"
            "process.stdout.write(JSON.stringify(o))"
        )
        cmd = f"node -e {shlex.quote(script)} {shlex.join(names)}"
        out = self._call(lambda h: h.run(cmd, cwd=REPO_DIR, timeout_s=30))
        return _VERSIONS.validate_json(out.stdout) if out.exit_code == 0 else {}

    def usage(self, packages: list[str]) -> UsageFacts:
        """D-58: where the project uses the upgraded packages, one step out included (the
        project's own TypeScript follows the names; see `warden.upgrade.usage.USAGE`)."""

        def run(h: SandboxHandle) -> UsageFacts:
            dep = self._ready(h)
            if dep.exit_code != 0:
                raise ToolError("dependencies did not install: " + output_tail(dep.stderr)[-300:])
            h.run(ENSURE_TS, cwd=REPO_DIR, timeout_s=180)
            out = _run_script(h, USAGE_SCRIPT, USAGE, packages, 120)
            if out.exit_code != 0:
                raise ToolError("the usage analysis failed: " + output_tail(out.stderr)[-300:])
            return parse_usage(out.stdout)

        return self._call(run)

    def package_changes(self, packages: list[str], names: dict[str, list[str]]) -> ChangeFacts:
        """D-59: what differs between the installed old version (beside the repo since the
        behaviour snapshot; without it only the new version is described) and the new one."""

        def run(h: SandboxHandle) -> ChangeFacts:
            dep = self._ready(h)
            if dep.exit_code != 0:
                raise ToolError("dependencies did not install: " + output_tail(dep.stderr)[-300:])
            h.run(ENSURE_TS, cwd=REPO_DIR, timeout_s=180)
            arg = {"packages": packages, "names": names, "old": OLD_DIR}
            out = _run_script(h, CHANGES_SCRIPT, CHANGES, arg, 120)
            if out.exit_code != 0:
                raise ToolError("the comparison failed: " + output_tail(out.stderr)[-300:])
            return parse_changes_facts(out.stdout)

        return self._call(run)

    def run_codemod(self, command: tuple[str, ...], keep_prefix: str = "src/") -> CodemodRun:
        """Run an allowlisted codemod (D-27) in the sandbox. Changes outside `keep_prefix` are
        reverted; kept files are recorded like agent writes (pushed; replayed if the sandbox is
        lost)."""

        def run(h: SandboxHandle) -> CodemodRun:
            dep = self._ready(h)
            if dep.exit_code != 0:
                return CodemodRun(
                    dep.exit_code, "npm ci failed: " + output_tail(dep.stderr), {}, []
                )
            try:
                out = h.run(
                    shlex.join(command),
                    cwd=REPO_DIR,
                    timeout_s=self._settings.sandbox_install_timeout_s,
                )
            except CommandTimeout as e:
                out = CommandOutput(124, "", str(e))
            status = h.run(
                "git status --porcelain --untracked-files=all", cwd=REPO_DIR, timeout_s=30
            )
            changed = _porcelain_paths(status.stdout)
            keep = sorted(p for p in changed if p.startswith(keep_prefix))
            drop = sorted((p, untracked) for p, untracked in changed.items() if p not in keep)
            tracked = [p for p, untracked in drop if not untracked]
            new = [p for p, untracked in drop if untracked]
            if tracked:
                h.run("git checkout -- " + shlex.join(tracked), cwd=REPO_DIR, timeout_s=30)
            if new:
                h.run("rm -f -- " + shlex.join(new), cwd=REPO_DIR, timeout_s=30)
            files = {p: h.read(f"{REPO_DIR}/{p}") for p in keep}
            tail = output_tail(out.stdout + "\n" + out.stderr)[-600:]
            return CodemodRun(out.exit_code, tail, files, [p for p, _ in drop])

        result = self._call(run)
        for path, content in result.files.items():
            db.save_workspace_file(self.job_id, path, content)
        return result

    def restore(self, files: dict[str, str]) -> None:
        """D-42: make the job's files exactly `files`: written files not in it go back to the
        repo's version, the rest get their saved content (record and sandbox both)."""
        current = db.workspace_files(self.job_id)
        drop = sorted(p for p in current if p not in files)
        for path in drop:
            db.forget_workspace_file(self.job_id, path)
        for path, content in files.items():
            if current.get(path) != content:
                db.save_workspace_file(self.job_id, path, content)

        def run(h: SandboxHandle) -> None:
            for path in drop:
                q = shlex.quote(safe_path(path))
                h.run(
                    f"git checkout -- {q} 2>/dev/null || rm -f -- {q}", cwd=REPO_DIR, timeout_s=30
                )
            for path, content in files.items():
                if current.get(path) != content:
                    h.write(f"{REPO_DIR}/{safe_path(path)}", content)

        self._call(run)

    # --- D-40: behaviour snapshots --------------------------------------------------------------

    def prepare_old(self) -> dict[str, str]:
        """Check out the old version (the merge-base with the default branch) beside the repo and
        install its dependencies. Returns its package.json and source files (tests excluded)."""
        s = self._settings
        branch = shlex.quote(f"origin/{self.repo.default_branch}")
        checkout = (
            f"base=$(git merge-base HEAD {branch}) && rm -rf {OLD_DIR} && git worktree prune && "
            f'git worktree add --quiet --detach {OLD_DIR} "$base"'
        )

        def run(h: SandboxHandle) -> dict[str, str]:
            out = h.run(checkout, cwd=REPO_DIR, timeout_s=s.sandbox_clone_timeout_s)
            if out.exit_code != 0:
                raise ToolError("old version checkout failed: " + output_tail(out.stderr)[-400:])
            dep = h.run(
                "npm ci --no-audit --no-fund", cwd=OLD_DIR, timeout_s=s.sandbox_install_timeout_s
            )
            if dep.exit_code != 0:
                raise ToolError("old version npm ci failed: " + output_tail(dep.stderr)[-400:])
            listed = h.run(
                f"git ls-files -- {CODE_PATHSPEC} | head -n 300", cwd=OLD_DIR, timeout_s=30
            )
            files = {"package.json": h.read(f"{OLD_DIR}/package.json")}
            total = 0
            for path in listed.stdout.split():
                if total > MAX_OLD_SOURCE_CHARS:
                    break
                with contextlib.suppress(FileNotFoundError):
                    files[path] = h.read(f"{OLD_DIR}/{path}")
                    total += len(files[path])
            return files

        try:
            return self._call(run)
        except CommandTimeout as e:
            raise ToolError(f"old version setup timed out: {e}") from e

    def run_probe(self, where: Literal["old", "new"], probe: str) -> str:
        """Run a guarded probe (D-40) in the old checkout or the job's repo; its JSON output."""
        cwd = OLD_DIR if where == "old" else REPO_DIR
        s = self._settings

        def run(h: SandboxHandle) -> str:
            if where == "new":
                dep = self._ready(h)
                if dep.exit_code != 0:
                    raise ToolError("npm ci failed: " + output_tail(dep.stderr)[-400:])
            for name, text in (("record.mts", RECORDER), ("run.mts", RUNNER), ("probe.mts", probe)):
                h.write(f"{cwd}/{PROBE_DIR}/{name}", text)
            try:
                out = h.run(RUN_COMMAND, cwd=cwd, timeout_s=s.sandbox_test_timeout_s)
                try:
                    return h.read(f"{cwd}/{OUT_FILE}")
                except FileNotFoundError:
                    log_tail = output_tail(out.stdout + "\n" + out.stderr)[-800:]
                    raise ToolError(f"the probe wrote no output: {log_tail}") from None
            except CommandTimeout as e:
                raise ToolError(f"the probe timed out: {e}") from e
            finally:
                with contextlib.suppress(CommandTimeout):
                    h.run(f"rm -rf {PROBE_DIR}", cwd=cwd, timeout_s=30)

        return self._call(run)


def _porcelain_paths(status: str) -> dict[str, bool]:
    """`git status --porcelain` -> {path: is_untracked}. Renames count as their new path."""
    out: dict[str, bool] = {}
    for line in status.splitlines():
        if len(line) < 4:
            continue
        path = line[3:].split(" -> ")[-1].strip().strip('"')
        if path.startswith("node_modules/"):
            continue
        out[path] = line.startswith("??")
    return out


# tsc's plain form `file(line,col): error TS…`, and its `pretty` form `file:line:col - error TS…`
# (a tsconfig with "pretty": true, as gts sets: held-out martian, 2026-12-18).
_TSC = re.compile(
    r"^(?P<file>[^\s(:]+)(?:\((?P<line>\d+),\d+\):|:(?P<pline>\d+):\d+ -) "
    r"error (?P<code>TS\d+): (?P<msg>.*)$"
)
_PASSING = re.compile(r"^\s*(\u2713|\u221a|ok\b)")


def closest_lines(current: str, old_text: str, radius: int = 2) -> str:
    """Recovery hint for a stale replace_in_file (D-37, live run 11 lost 10 steps retrying text
    the codemod had already changed): the file's current lines nearest to old_text's first line."""
    lines = current.splitlines()
    first = next((ln.strip() for ln in old_text.splitlines() if ln.strip()), "")
    stripped = [ln.strip() for ln in lines]
    match = difflib.get_close_matches(first, stripped, n=1, cutoff=0.4) if first else []
    if not match:
        return "Read the file and copy the exact text to replace."
    n = stripped.index(match[0])
    shown = "\n".join(
        f"{k + 1:>4}  {lines[k]}"
        for k in range(max(0, n - radius), min(len(lines), n + radius + 1))
    )
    return (
        "The file may have changed (an earlier edit or the codemod). Its current lines closest to "
        f"your old_text are:\n{shown}\nCopy old_text from these (without the line numbers)."
    )


def _both(out: CommandOutput) -> str:
    return out.stdout + "\n" + out.stderr


def own_compile_errors(text: str) -> bool:
    """Whether a failed install's log holds TypeScript errors in the project's own files: the
    dependencies installed, and the project's lifecycle script (its `prepare` build) failed."""
    for line in _ANSI.sub("", text).splitlines():
        m = _TSC.match(line.strip())
        if m and not m["file"].startswith("node_modules"):
            return True
    return False


_QUOTED_TYPE = re.compile(r"'([^'\n]{120,})'")
MESSAGE_CHARS = 420
REASON_CHARS = 420


def shorten_types(message: str, limit: int) -> str:
    """A compiler message with its long quoted types cut in the middle, so that what it says about
    them stays readable; then the whole cut to `limit`."""
    short = _QUOTED_TYPE.sub(lambda m: f"'{m[1][:70]} ... {m[1][-30:]}'", message)
    return short if len(short) <= limit else short[: limit - 4] + " ..."


def _explanation(lines: list[str], start: int) -> list[str]:
    """The lines under the error at `start` that explain it: tsc indents each one deeper than the
    error. They end at a blank line (tsc's pretty form then shows the code) or the next error."""
    indent = len(lines[start]) - len(lines[start].lstrip())
    out: list[str] = []
    for line in lines[start + 1 :]:
        if len(line) - len(line.lstrip()) <= indent or not line.strip() or _TSC.match(line.strip()):
            break
        out.append(line.strip())
    return out


def failure_report(text: str, limit: int = 3_000) -> str:
    """A failing test run, compact: TypeScript errors grouped by file, or the failing vitest lines.
    Smaller tool results leave more of the job's token budget for fixing (D-27).

    D-60: with the reason TypeScript gives last. For a type that changed shape the first line only
    lists two long types; the line that says "Property 'table_row' is missing" comes at the end,
    and was dropped (9 runs on one project never saw it)."""
    text = _ANSI.sub("", text)
    lines = text.splitlines()
    errors: dict[str, list[tuple[str, str]]] = {}  # file -> (error, its reason or "")
    for n, line in enumerate(lines):
        m = _TSC.match(line.strip())
        if m:
            message = shorten_types(m["msg"], MESSAGE_CHARS)
            why = _explanation(lines, n)
            errors.setdefault(m["file"], []).append(
                (
                    f"  line {m['line'] or m['pline']}: {m['code']} {message}",
                    f"    because: {shorten_types(why[-1], REASON_CHARS)}" if why else "",
                )
            )
    if errors:
        total = sum(len(v) for v in errors.values())
        head = f"TypeScript errors: {total} in {len(errors)} files (tests did not run):"
        # every error first, then reasons while there is room; the same reason only once
        room = limit - len(head) - sum(len(f) + 1 for f in errors)
        room -= sum(len(e) + 1 for found in errors.values() for e, _ in found)
        said: set[str] = set()
        out = [head]
        for file in sorted(errors):
            out.append(file)
            for error, reason in errors[file]:
                out.append(error)
                if reason and reason not in said and len(reason) + 1 <= room:
                    out.append(reason)
                    said.add(reason)
                    room -= len(reason) + 1
        report = "\n".join(out)
        if len(report) > limit:
            report = report[:limit].rsplit("\n", 1)[0] + "\n[... more errors cut]"
        return report
    kept = [ln for ln in text.splitlines() if ln.strip() and not _PASSING.match(ln)]
    return output_tail("\n".join(kept))


def output_tail(text: str) -> str:
    text = _ANSI.sub("", text).strip()
    if len(text) <= TEST_OUTPUT_TAIL_CHARS:
        return text
    return (
        f"[... {len(text) - TEST_OUTPUT_TAIL_CHARS} earlier characters cut]\n"
        + text[-TEST_OUTPUT_TAIL_CHARS:]
    )


def backend_from_last_session(job_id: str, provider: SandboxProvider) -> SandboxBackend | None:
    """Rebuild a job's backend in a process that did not create it (recovery after a restart)."""
    session = db.latest_session(job_id)
    if session is None:
        return None
    repo = RepoSpec(session.repo_url, session.ref, session.default_branch)
    return SandboxBackend(job_id, repo, provider)
