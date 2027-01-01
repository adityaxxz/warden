"""In-memory stand-in for E2B (D-07) that understands the backend's real commands.

`git init ...` (the clone) seeds the repo files, the install command counts `npm ci` runs per
lockfile
version, `npm test` passes when every expectation (path -> required text) holds, and `git grep`
searches the in-memory files. A killed sandbox raises `SandboxGone` like the real wrapper does.
"""

import difflib
import json
import re
import shlex
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

from warden.integrations.e2b_sandbox import CommandOutput, SandboxGone
from warden.tools.checks import CHECK_DIR
from warden.tools.sandbox import (
    CHANGES_SCRIPT,
    CHECK_SCRIPT,
    ESM_SCRIPT,
    FORMAT_COMMAND,
    LOCK_UPDATED,
    MARK_INSTALLED,
    MEMBERS_SCRIPT,
    NODE_HEAP,
    OLD_DIR,
    REPO_DIR,
    RESOLVE_SCRIPT,
    TEST_COMMAND,
    USAGE_SCRIPT,
)
from warden.tools.shell import RESTORE, SNAPSHOT
from warden.upgrade.snapshot import OUT_FILE, PROBE_DIR, TSX

LOCKFILE = f"{REPO_DIR}/package-lock.json"


class FakeSandbox:
    def __init__(self, sandbox_id: str, provider: "FakeProvider") -> None:
        self._id = sandbox_id
        self.provider = provider
        self.files: dict[str, str] = {}
        self.alive = True
        self.commands: list[str] = []
        self.keep_alive_calls: list[int] = []
        self._installed_lock: str | None = None
        self._lock_made_for = ""  # the package.json the lockfile matches (D-48)
        self._install_marked = False  # MARK_INSTALLED ran: npm ci counts as done
        self._kept: dict[str, str] | None = None  # D-66: the repository before a command
        self._built: set[str] = set()  # where the build script has run

    @property
    def sandbox_id(self) -> str:
        return self._id

    def _check(self) -> None:
        if not self.alive:
            raise SandboxGone(f"sandbox {self._id} not found")

    def run(self, cmd: str, *, cwd: str | None = None, timeout_s: float = 60) -> CommandOutput:
        self._check()
        self.commands.append(cmd)
        if " bash -c " in cmd and cmd.startswith("export PATH="):  # D-66: run_bounded
            words = shlex.split(cmd.split(" bash -c ", 1)[1].split(' > "$o"', 1)[0])
            code, said = self._bounded(words[0].removeprefix(NODE_HEAP), cwd or "")
            return CommandOutput(0, f"{code}\n{said}", "")
        if cmd == SNAPSHOT:
            self._kept = {p: c for p, c in self.files.items() if p.startswith(REPO_DIR + "/")}
            return CommandOutput(0, "warden-snapshot", "")
        if cmd == RESTORE:
            if self._kept is None or self.provider.restore_fails:
                return CommandOutput(1, "", "fatal: not a git repository")
            now = {p: c for p, c in self.files.items() if p.startswith(REPO_DIR + "/")}
            touched = sorted(
                p for p in now.keys() | self._kept.keys() if now.get(p) != self._kept.get(p)
            )
            self.files = {p: c for p, c in self.files.items() if p not in now} | self._kept
            lines = [f"changed {p.removeprefix(REPO_DIR + '/')}" for p in touched]
            return CommandOutput(0, "\n".join([*lines, "warden-restored"]), "")
        if CHECK_DIR in cmd and cmd.startswith("rm -rf"):  # D-66: the clean checkout
            self.files = {p: c for p, c in self.files.items() if not p.startswith(CHECK_DIR + "/")}
            self._built.discard(CHECK_DIR)
            if "git worktree add" in cmd:
                for path, content in self.provider.repo_files.items():
                    self.files[f"{CHECK_DIR}/{path}"] = content
            return CommandOutput(0, "", "")
        if cmd == f"test -d {OLD_DIR}/node_modules":
            there = any(p.startswith(OLD_DIR + "/") for p in self.files)
            return CommandOutput(0 if there else 1, "", "")
        if cmd.startswith("git status --porcelain --untracked-files=no"):
            rebuilt = self.provider.rebuilt if cwd in self._built else []
            return CommandOutput(0, "\n".join(f" M {p}" for p in rebuilt), "")
        if cmd.startswith("test -f ") and cwd:
            return CommandOutput(0 if f"{cwd}/{cmd.split()[-1]}" in self.files else 1, "", "")
        if FORMAT_COMMAND in cmd:  # D-56: the project's formatters over the agent's files
            files = shlex.split(cmd.split("; ", 1)[0])[2:]  # after `set --`
            self.provider.format_runs.append(files)
            for path in files if self.provider.format_tools.strip() else []:
                if path in self.provider.formatted:
                    self.files[f"{REPO_DIR}/{path}"] = self.provider.formatted[path]
            return CommandOutput(0, self.provider.format_tools, "")
        if cmd.startswith("git init"):  # the job's ref and the default branch
            if self.provider.clone_fails:
                return CommandOutput(128, "", "fatal: repository not found")
            self.files = {f"{REPO_DIR}/{p}": c for p, c in self.provider.repo_files.items()}
            self._lock_made_for = self.files.get(f"{REPO_DIR}/package.json", "")
            return CommandOutput(0, "", "")
        if "process.versions.node" in cmd:
            self.provider.node_setups += 1
            if self.provider.node_fails:
                return CommandOutput(1, "", "n: download failed")
            return CommandOutput(0, "v22.23.5", "")
        if "git worktree add" in cmd:  # D-40: the old version beside the repo
            if self.provider.old_files is None:
                return CommandOutput(127, "", "fake sandbox: no old version")
            for path, content in self.provider.old_files.items():
                self.files[f"{OLD_DIR}/{path}"] = content
            return CommandOutput(0, "", "")
        if cmd.startswith("git ls-files") and cwd == OLD_DIR:
            old = self.provider.old_files or {}
            return CommandOutput(0, "\n".join(p for p in old if p.startswith("src/")), "")
        if TSX in cmd:  # D-40: a probe run, old or new
            self.provider.probe_runs.append("old" if cwd == OLD_DIR else "new")
            probe = self.files.get(f"{cwd}/{PROBE_DIR}/probe.mts", "")
            self.provider.probes.append(probe)
            outputs = self.provider.probe_outputs
            if outputs is None:
                return CommandOutput(1, "", "no probe outputs")
            repo = {
                p[len(REPO_DIR) + 1 :]: c for p, c in self.files.items() if p.startswith(REPO_DIR)
            }
            data = outputs("old" if cwd == OLD_DIR else "new", repo)
            self.files[f"{cwd}/{OUT_FILE}"] = json.dumps(data)
            return CommandOutput(0, "", "")
        if cmd.startswith(f"rm -rf {PROBE_DIR}"):
            prefix = f"{cwd}/{PROBE_DIR}/"
            for path in [p for p in self.files if p.startswith(prefix)]:
                del self.files[path]
            return CommandOutput(0, "", "")
        if "npm ci" in cmd:
            installed = "added 40 packages"
            # D-48: a package.json the lockfile was not made for makes `npm ci` refuse; the
            # install script then runs `npm install`, which rewrites the lockfile to match.
            pkg = self.files.get(f"{REPO_DIR}/package.json", "")
            if pkg != self._lock_made_for:
                self.files[LOCKFILE] = (self.files.get(LOCKFILE) or "") + f"\n// for {hash(pkg)}"
                self._lock_made_for = pkg
                self.provider.lock_updates += 1
                installed = f"{LOCK_UPDATED}\n{installed}"
            lock = self.files.get(LOCKFILE)
            if self._installed_lock != lock:
                self.provider.installs += 1
                self._installed_lock = lock
            if not self._install_marked:  # npm ci runs the project's `prepare` build last
                broken = [
                    err
                    for p, err in self.provider.prepare_errors.items()
                    if self.provider.expectations.get(p, "")
                    not in self.files.get(f"{REPO_DIR}/{p}", "")
                ]
                if broken:
                    log = "> demo@1.0.0 prepare\n> tsc\n\n" + "\n".join(broken)
                    return CommandOutput(1, installed, log + "\nnpm error command sh -c tsc")
            return CommandOutput(0, installed, "")
        if cmd == MARK_INSTALLED:  # the dependencies are in; only the project's build failed
            self._install_marked = True
            self.provider.install_marks += 1
            return CommandOutput(0, "", "")
        if cmd.startswith("npx "):  # an allowlisted codemod (D-27)
            self.provider.codemods.append(cmd)
            for path, content in self.provider.codemod_edits.items():
                self.files[f"{REPO_DIR}/{path}"] = content
            return CommandOutput(0, "codemod done", "")
        if cmd.startswith("git status --porcelain"):
            lines: list[str] = []
            for full, content in sorted(self.files.items()):
                path = full.removeprefix(REPO_DIR + "/")
                original = self.provider.repo_files.get(path)
                if original is None:
                    lines.append(f"?? {path}")
                elif original != content:
                    lines.append(f" M {path}")
            return CommandOutput(0, "\n".join(lines), "")
        if cmd.startswith("git diff -U0"):  # src_diff (D-36): what changed since the clone
            prefix = shlex.split(cmd.split(" | head")[0])[-1].rstrip("/") + "/"
            parts: list[str] = []
            for full, content in sorted(self.files.items()):
                path = full.removeprefix(REPO_DIR + "/")
                original = self.provider.repo_files.get(path)
                if not path.startswith(prefix) or original is None or original == content:
                    continue
                parts.extend(
                    ln.rstrip("\n")
                    for ln in difflib.unified_diff(
                        original.splitlines(),
                        content.splitlines(),
                        f"a/{path}",
                        f"b/{path}",
                        n=0,
                        lineterm="",
                    )
                )
            return CommandOutput(0, "\n".join(parts), "")
        if cmd.startswith("git checkout -- "):
            # D-42 reverts with `git checkout -- f 2>/dev/null || rm -f -- f`: an untracked file
            # (one the job created) is removed instead
            words = shlex.split(cmd.split(" 2>/dev/null")[0].split(" || ")[0])
            for path in words[3:]:
                if path in self.provider.repo_files:
                    self.files[f"{REPO_DIR}/{path}"] = self.provider.repo_files[path]
                else:
                    self.files.pop(f"{REPO_DIR}/{path}", None)
            return CommandOutput(0, "", "")
        if cmd.startswith("git ls-files --error-unmatch -- "):  # D-64: is it in the repository?
            return CommandOutput(
                0 if shlex.split(cmd)[4] in self.provider.repo_files else 1, "", ""
            )
        if cmd.startswith("rm -f -- "):
            for path in shlex.split(cmd)[3:]:
                self.files.pop(f"{REPO_DIR}/{path}", None)
            return CommandOutput(0, "", "")
        if (
            ESM_SCRIPT.removesuffix(".cjs") in cmd and "node " in cmd
        ):  # D-65: the Jest setup it proposes
            self.provider.esm_requests.append(json.loads(shlex.split(cmd)[-1]))
            return CommandOutput(0, json.dumps(self.provider.esm_setup or {}), "")
        if cmd == TEST_COMMAND:
            return self._tests(REPO_DIR)
        if cmd == CHECK_SCRIPT:  # the typecheck/build script run_tests runs first
            broken = [
                err
                for p, err in self.provider.build_errors.items()
                if self.provider.expectations.get(p, "")
                not in self.files.get(f"{REPO_DIR}/{p}", "")
            ]
            self.provider.checks += 1
            return CommandOutput(2 if broken else 0, "\n".join(broken), "")
        if "@@WARDEN-LINE@@" in cmd or cmd.startswith("{ sed"):  # source_lines (D-30)
            out: list[str] = []
            for line_no, path in re.findall(r"sed -n '(\d+)p' (\S+?);", cmd + ";"):
                text = self.files.get(f"{REPO_DIR}/{shlex.split(path)[0]}", "")
                lines = text.splitlines()
                n = int(line_no)
                out.append(lines[n - 1] if 0 < n <= len(lines) else "")
            return CommandOutput(0, "\n@@WARDEN-LINE@@\n".join(out), "")
        if cmd.startswith("cd node_modules && grep -rnE"):  # api_lookup (D-30)
            parts = shlex.split(cmd.split("&&", 1)[1].split("2>/dev/null")[0])
            rx = re.compile(_posix_to_python(parts[parts.index("-e") + 1]))
            dirs = parts[parts.index("--") + 1 :]
            found: list[str] = []
            for full, text in sorted(self.files.items()):
                rel = full.removeprefix(f"{REPO_DIR}/node_modules/")
                if rel == full or not rel.endswith(".d.ts"):
                    continue
                if not any(rel.startswith(d + "/") for d in dirs):
                    continue
                lines = text.splitlines()
                for n, ln in enumerate(lines, 1):
                    if rx.search(ln):  # like grep -B2: two lines of context, marked with "-"
                        found += [f"{rel}-{k}-{lines[k - 1]}" for k in range(max(1, n - 2), n)]
                        found.append(f"{rel}:{n}:{ln}")
            return CommandOutput(0 if found else 1, "\n".join(found), "")
        if cmd.startswith("cd node_modules && grep -rnF"):  # search_code in the types (D-62)
            parts = shlex.split(cmd.split("&&", 1)[1].split("2>/dev/null")[0])
            query, dirs = parts[parts.index("-e") + 1], parts[parts.index("--") + 1 :]
            typed = [
                f"{rel}:{n}:{ln}"
                for full, text in sorted(self.files.items())
                if (rel := full.removeprefix(f"{REPO_DIR}/node_modules/")) != full
                and rel.endswith(".d.ts")
                and any(rel.startswith(d + "/") for d in dirs)
                for n, ln in enumerate(text.splitlines(), 1)
                if query in ln
            ]
            return CommandOutput(0 if typed else 1, "\n".join(typed), "")
        if cmd.startswith("test -f "):
            return CommandOutput(0 if cmd.split()[-1] in self.files else 1, "", "")
        if "warden-ts" in cmd:  # D-53: the pinned TypeScript for analysis is "installed"
            return CommandOutput(0, "", "")
        if MEMBERS_SCRIPT.removesuffix(".cjs") in cmd:  # D-53: member and name hints
            self.provider.member_runs += 1
            return CommandOutput(0, json.dumps(self.provider.member_hints or []), "")
        if cmd.startswith("node -e") and "JSON.stringify(o)" in cmd:  # D-59: installed_versions
            asked = [n for n in shlex.split(cmd)[3:] if n in self.provider.hoisted]
            return CommandOutput(0, json.dumps({n: self.provider.hoisted[n] for n in asked}), "")
        if CHANGES_SCRIPT.removesuffix(".cjs") in cmd:  # D-59: old and new version compared
            self.provider.changes_requests.append(json.loads(shlex.split(cmd)[-1]))
            if self.provider.package_changes is None:
                return CommandOutput(1, "", "fake sandbox: no package changes")
            return CommandOutput(0, json.dumps(self.provider.package_changes), "")
        if USAGE_SCRIPT.removesuffix(".cjs") in cmd:  # D-58: the usage map
            self.provider.usage_requests.append(json.loads(shlex.split(cmd)[-1]))
            if self.provider.usage is None:
                return CommandOutput(1, "", "fake sandbox: no usage facts")
            return CommandOutput(0, json.dumps(self.provider.usage), "")
        if RESOLVE_SCRIPT.removesuffix(".cjs") in cmd:  # D-51: the import resolver
            requests = json.loads(shlex.split(cmd)[-1])  # the JSON argument
            self.provider.resolver_requests.append(requests)
            meta = json.loads(self.files.get(f"{REPO_DIR}/package.json", "{}") or "{}")
            deps = {**meta.get("devDependencies", {}), **meta.get("dependencies", {})}
            modules = self.provider.import_facts(requests) if self.provider.import_facts else []
            return CommandOutput(0, json.dumps({"deps": deps, "modules": modules}), "")
        if cmd.startswith("git grep"):
            parts = shlex.split(cmd.split(" | head")[0])  # the regex may contain |
            query = parts[parts.index("-e") + 1]
            regex = re.compile(_posix_to_python(query)) if "-E" in parts else None
            code_only = "':(exclude)test/**'" in cmd
            hits: list[str] = []
            for path, text in sorted(self.files.items()):
                rel = path.removeprefix(REPO_DIR + "/")
                if "/node_modules/" in path:
                    continue
                if code_only and (
                    rel.startswith("test/") or not re.search(r"\.[cm]?[jt]sx?$", rel)
                ):
                    continue
                for n, line in enumerate(text.splitlines(), start=1):
                    if regex.search(line) if regex else query in line:
                        hits.append(f"{rel}:{n}:{line}")
            return CommandOutput(0 if hits else 1, "\n".join(hits), "")
        return CommandOutput(127, "", f"fake sandbox: unknown command {cmd!r}")

    def _tests(self, base: str) -> CommandOutput:
        """`npm test` over the files in one checkout."""
        if self.provider.esm_setup is not None:
            self.provider.test_runs += 1
            chain = self.provider.esm_setup.get("packages") or ["pkg"]
            if not self.provider.esm_fixed or f"{base}/jest-esm-resolver.cjs" not in self.files:
                said = f"FAIL a.test.ts\n    Cannot find module '{chain[0]}' from 'src/index.ts'"
                return CommandOutput(1, "", f"{said}\nTest Suites: 1 failed, 1 total")
        failing = [
            p
            for p, needle in self.provider.expectations.items()
            if needle not in self.files.get(f"{base}/{p}", "")
            and p not in self.provider.build_errors  # only the build catches these
        ]
        ts = self.provider.ts_errors
        compile_errors = [ts[p] for p in failing if p in ts]
        if compile_errors:  # like tsc: the tests do not run while the code does not compile
            return CommandOutput(2, "\n".join(compile_errors), "")
        if failing:
            return CommandOutput(1, "noise\n" * 2000 + f"FAIL {', '.join(failing)}", "")
        return CommandOutput(0, "Tests  3 passed (3)", "")

    def _bounded(self, command: str, cwd: str) -> tuple[int, str]:
        """D-66: a command with its own time limit: the project's scripts, or one of the agent."""
        p = self.provider
        if command.startswith("npm ci") and cwd == CHECK_DIR:
            p.clean_installs += 1
            return (1, p.clean_install_error) if p.clean_install_error else (0, "added 40 packages")
        if command == "npm test":
            out = self._tests(cwd)
            return out.exit_code, (out.stdout + out.stderr)[-3_000:]
        if command.startswith("npm run -s "):
            name = command.split()[-1]
            p.script_runs.append((name, cwd))
            if name == "build":
                self._built.add(cwd)
            if cwd == OLD_DIR:
                return (1, f"{name} needs a secret") if name in p.old_failing else (0, "ok")
            path, needle = p.script_needs.get(name, ("", ""))
            if needle and needle not in self.files.get(f"{cwd}/{path}", ""):
                return 1, f"Error: {name} failed in {path}\n    at run (/x/y.js:1:2)"
            return 0, "ok"
        if command.startswith("node ") and cwd in (OLD_DIR, CHECK_DIR) and p.starts:
            return p.starts("old" if cwd == OLD_DIR else "new")
        p.agent_commands.append(command)
        if p.on_command:
            p.on_command(self, command)
        return p.command_result

    def read(self, path: str) -> str:
        self._check()
        if path not in self.files:
            raise FileNotFoundError(path)
        return self.files[path]

    def write(self, path: str, content: str) -> None:
        self._check()
        if path.startswith("/tmp/") and path in self.files:  # noqa: S108 (a sandbox path)
            # like E2B: a file in /tmp is never overwritten (live jira jobs, 2026-12-17)
            raise RuntimeError(f"500: error opening file: open {path}: permission denied")
        self.files[path] = content

    def keep_alive(self, timeout_s: int) -> None:
        self._check()
        self.keep_alive_calls.append(timeout_s)

    def kill(self) -> None:
        self.alive = False


@dataclass
class FakeProvider:
    repo_files: dict[str, str]
    expectations: dict[str, str] = field(default_factory=dict[str, str])
    clone_fails: bool = False
    node_fails: bool = False
    node_setups: int = 0
    sandboxes: dict[str, FakeSandbox] = field(default_factory=dict[str, FakeSandbox])
    installs: int = 0
    # D-65: what the setup script proposes; until it is applied (and only if `esm_fixed`) Jest
    # cannot load the first of its packages
    esm_setup: dict[str, Any] | None = None
    esm_fixed: bool = True
    esm_requests: list[dict[str, Any]] = field(default_factory=list[dict[str, Any]])
    test_runs: int = 0
    created: int = 0
    create_metadata: list[dict[str, str]] = field(default_factory=list[dict[str, str]])
    # What a codemod run changes (D-27), and the codemod commands that ran.
    codemod_edits: dict[str, str] = field(default_factory=dict[str, str])
    codemods: list[str] = field(default_factory=list[str])
    # D-37: a failing expectation for one of these paths is reported as this tsc line instead
    # ("src/x.ts(3,10): error TS2339: ..."), so the work order sees a compiler error.
    ts_errors: dict[str, str] = field(default_factory=dict[str, str])
    # D-47 amendment: a failing expectation for one of these paths fails only the repo's
    # typecheck/build script (this line is its output); `npm test` passes regardless, like a
    # project whose tests never load the broken module.
    build_errors: dict[str, str] = field(default_factory=dict[str, str])
    # npm ci runs the project's own `prepare` build (a library like martian): its error lines
    prepare_errors: dict[str, str] = field(default_factory=dict[str, str])
    install_marks: int = 0
    checks: int = 0
    lock_updates: int = 0  # D-48: npm install runs that rewrote the lockfile
    # D-40: the old version's files (None: no old checkout, so no snapshot), and what a probe run
    # records, from "old"/"new" and the repo's current files.
    old_files: dict[str, str] | None = None
    probe_outputs: Callable[[str, dict[str, str]], dict[str, object]] | None = None
    probe_runs: list[str] = field(default_factory=list[str])
    probes: list[str] = field(default_factory=list[str])
    # D-51: the resolver's modules for the requested (import path, names); None: none moved
    import_facts: Callable[[list[list[object]]], list[dict[str, object]]] | None = None
    resolver_requests: list[object] = field(default_factory=list[object])
    # D-53: what the member-hint script reports after a failing compile, and how often it ran
    member_hints: list[dict[str, object]] | None = None
    member_runs: int = 0
    # D-58: what the usage script reports (None: it fails), and the packages it was asked about
    usage: dict[str, object] | None = None
    usage_requests: list[list[str]] = field(default_factory=list[list[str]])
    # D-59: packages in node_modules that package.json may not list, with their versions; what the
    # old-and-new comparison reports (None: it fails) and what it was asked
    hoisted: dict[str, str] = field(default_factory=dict[str, str])
    package_changes: dict[str, object] | None = None
    changes_requests: list[dict[str, object]] = field(default_factory=list[dict[str, object]])
    # D-56: what the project's formatters turn a file into, which of them the project configures
    # (the command's output), and the file lists they ran on
    formatted: dict[str, str] = field(default_factory=dict[str, str])
    format_tools: str = "prettier\neslint"
    format_runs: list[list[str]] = field(default_factory=list[list[str]])

    # D-66: which of the old version's scripts fail there; what a script needs in a file to pass on
    # the new one; tracked files the build rewrites; how the entry file starts ("old"/"new"); the
    # agent's own commands, what they answer, and what they do to the sandbox
    old_failing: set[str] = field(default_factory=set[str])
    script_needs: dict[str, tuple[str, str]] = field(default_factory=dict[str, tuple[str, str]])
    script_runs: list[tuple[str, str]] = field(default_factory=list[tuple[str, str]])
    rebuilt: list[str] = field(default_factory=list[str])
    starts: Callable[[str], tuple[int, str]] | None = None
    clean_installs: int = 0
    clean_install_error: str = ""
    agent_commands: list[str] = field(default_factory=list[str])
    command_result: tuple[int, str] = (0, "done")
    on_command: Callable[["FakeSandbox", str], None] | None = None
    restore_fails: bool = False

    def create(self, *, timeout_s: int, metadata: dict[str, str]) -> FakeSandbox:
        self.created += 1
        self.create_metadata.append(metadata)
        sbx = FakeSandbox(f"sbx-{self.created}", self)
        self.sandboxes[sbx.sandbox_id] = sbx
        return sbx

    def connect(self, sandbox_id: str, *, timeout_s: int) -> FakeSandbox:
        sbx = self.sandboxes.get(sandbox_id)
        if sbx is None or not sbx.alive:
            raise SandboxGone(f"sandbox {sandbox_id} not found")
        return sbx

    def only(self) -> FakeSandbox:
        (sbx,) = [s for s in self.sandboxes.values() if s.alive]
        return sbx


def _posix_to_python(rx: str) -> str:
    """The fake runs grep's POSIX classes through Python's re."""
    return rx.replace("[:alnum:]", "A-Za-z0-9").replace("[[:space:]]", "\\s")
