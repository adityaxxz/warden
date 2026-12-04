"""In-memory stand-in for E2B (D-07) that understands the backend's real commands.

`git clone ...` seeds the repo files, the install command counts `npm ci` runs per lockfile
version, `npm test` passes when every expectation (path -> required text) holds, and `git grep`
searches the in-memory files. A killed sandbox raises `SandboxGone` like the real wrapper does.
"""

import shlex
from dataclasses import dataclass, field

from warden.integrations.e2b_sandbox import CommandOutput, SandboxGone
from warden.tools.sandbox import REPO_DIR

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

    @property
    def sandbox_id(self) -> str:
        return self._id

    def _check(self) -> None:
        if not self.alive:
            raise SandboxGone(f"sandbox {self._id} not found")

    def run(self, cmd: str, *, cwd: str | None = None, timeout_s: float = 60) -> CommandOutput:
        self._check()
        self.commands.append(cmd)
        if "git clone" in cmd:
            if self.provider.clone_fails:
                return CommandOutput(128, "", "fatal: repository not found")
            self.files = {f"{REPO_DIR}/{p}": c for p, c in self.provider.repo_files.items()}
            return CommandOutput(0, "", "")
        if "process.versions.node" in cmd:
            self.provider.node_setups += 1
            if self.provider.node_fails:
                return CommandOutput(1, "", "n: download failed")
            return CommandOutput(0, "v22.23.5", "")
        if "npm ci" in cmd:
            lock = self.files.get(LOCKFILE)
            if self._installed_lock != lock:
                self.provider.installs += 1
                self._installed_lock = lock
            return CommandOutput(0, "added 40 packages", "")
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
        if cmd.startswith("git checkout -- "):
            for path in shlex.split(cmd)[3:]:
                self.files[f"{REPO_DIR}/{path}"] = self.provider.repo_files[path]
            return CommandOutput(0, "", "")
        if cmd.startswith("rm -f -- "):
            for path in shlex.split(cmd)[3:]:
                self.files.pop(f"{REPO_DIR}/{path}", None)
            return CommandOutput(0, "", "")
        if cmd == "npm test":
            failing = [
                p
                for p, needle in self.provider.expectations.items()
                if needle not in self.files.get(f"{REPO_DIR}/{p}", "")
            ]
            if failing:
                return CommandOutput(1, "noise\n" * 2000 + f"FAIL {', '.join(failing)}", "")
            return CommandOutput(0, "Tests  3 passed (3)", "")
        if cmd.startswith("git grep"):
            query = shlex.split(cmd)[shlex.split(cmd).index("-e") + 1]
            hits = [
                f"{path.removeprefix(REPO_DIR + '/')}:{n}:{line}"
                for path, text in sorted(self.files.items())
                for n, line in enumerate(text.splitlines(), start=1)
                if query in line and "/node_modules/" not in path
            ]
            return CommandOutput(0 if hits else 1, "\n".join(hits), "")
        return CommandOutput(127, "", f"fake sandbox: unknown command {cmd!r}")

    def read(self, path: str) -> str:
        self._check()
        if path not in self.files:
            raise FileNotFoundError(path)
        return self.files[path]

    def write(self, path: str, content: str) -> None:
        self._check()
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
    created: int = 0
    create_metadata: list[dict[str, str]] = field(default_factory=list[dict[str, str]])
    # What a codemod run changes (D-27), and the codemod commands that ran.
    codemod_edits: dict[str, str] = field(default_factory=dict[str, str])
    codemods: list[str] = field(default_factory=list[str])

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
