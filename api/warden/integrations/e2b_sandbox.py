"""E2B wrapper (D-07): the only module that imports the e2b SDK.

The rest of Warden talks to `SandboxProvider` / `SandboxHandle`, so tests use an in-memory fake
and the SDK's exception zoo is translated in one place:
- the sandbox is gone (killed, expired, unreachable) -> `SandboxGone` (the caller recreates it)
- a command ran past its timeout                     -> `CommandTimeout`
- a missing file                                     -> `FileNotFoundError`

The sandbox never receives secrets: sandboxes are created without environment variables, and
every command gets the same fixed, non-secret environment (`SAFE_ENV`). No caller can add more.
"""

import contextlib
from dataclasses import dataclass
from typing import Protocol

from e2b import CommandExitException, Sandbox
from e2b.exceptions import (
    FileNotFoundException,
    SandboxNotFoundException,
    SandboxNotRunningException,
    SandboxUnreachableException,
    TimeoutException,
)

# Plain, readable test output; the only environment a sandbox command ever gets.
SAFE_ENV: dict[str, str] = {"CI": "1", "NO_COLOR": "1", "FORCE_COLOR": "0"}


class SandboxGone(Exception):
    """The sandbox no longer exists or cannot be reached."""


class CommandTimeout(Exception):
    """A command ran past its timeout."""


@dataclass(frozen=True)
class CommandOutput:
    exit_code: int
    stdout: str
    stderr: str


class SandboxHandle(Protocol):
    @property
    def sandbox_id(self) -> str: ...

    def run(self, cmd: str, *, cwd: str | None = None, timeout_s: float = 60) -> CommandOutput: ...

    def read(self, path: str) -> str: ...

    def write(self, path: str, content: str) -> None: ...

    def keep_alive(self, timeout_s: int) -> None: ...

    def kill(self) -> None: ...


class SandboxProvider(Protocol):
    def create(self, *, timeout_s: int, metadata: dict[str, str]) -> SandboxHandle: ...

    def connect(self, sandbox_id: str, *, timeout_s: int) -> SandboxHandle: ...


def _gone(e: Exception) -> bool:
    return isinstance(
        e, SandboxNotFoundException | SandboxNotRunningException | SandboxUnreachableException
    )


class E2BSandbox:
    def __init__(self, sandbox: Sandbox) -> None:
        self._sbx = sandbox

    @property
    def sandbox_id(self) -> str:
        return self._sbx.sandbox_id

    def run(self, cmd: str, *, cwd: str | None = None, timeout_s: float = 60) -> CommandOutput:
        try:
            r = self._sbx.commands.run(cmd, cwd=cwd, timeout=timeout_s, envs=dict(SAFE_ENV))
        except CommandExitException as e:
            return CommandOutput(e.exit_code, str(e.stdout or ""), str(e.stderr or ""))
        except TimeoutException as e:
            if _gone(e):
                raise SandboxGone(str(e)) from e
            raise CommandTimeout(f"command timed out after {timeout_s:.0f} s") from e
        except SandboxNotFoundException as e:
            raise SandboxGone(str(e)) from e
        return CommandOutput(r.exit_code, r.stdout or "", r.stderr or "")

    def read(self, path: str) -> str:
        try:
            return str(self._sbx.files.read(path))
        except FileNotFoundException as e:
            raise FileNotFoundError(path) from e
        except (SandboxNotFoundException, TimeoutException) as e:
            raise SandboxGone(str(e)) from e

    def write(self, path: str, content: str) -> None:
        try:
            self._sbx.files.write(path, content)  # pyright: ignore[reportUnknownMemberType]  (SDK's IO[Unknown] overload)
        except (SandboxNotFoundException, TimeoutException) as e:
            raise SandboxGone(str(e)) from e

    def keep_alive(self, timeout_s: int) -> None:
        try:
            self._sbx.set_timeout(timeout_s)
        except (SandboxNotFoundException, TimeoutException) as e:
            raise SandboxGone(str(e)) from e

    def kill(self) -> None:
        with contextlib.suppress(SandboxNotFoundException):  # already gone: goal reached
            self._sbx.kill()


class E2BProvider:
    def __init__(self, api_key: str, template: str = "base") -> None:
        self._api_key = api_key
        self._template = template

    def create(self, *, timeout_s: int, metadata: dict[str, str]) -> SandboxHandle:
        # No `envs`: nothing from Warden's environment reaches the sandbox.
        sbx = Sandbox.create(
            template=self._template,
            timeout=timeout_s,
            metadata=metadata,
            allow_internet_access=True,
            api_key=self._api_key,
        )
        return E2BSandbox(sbx)

    def connect(self, sandbox_id: str, *, timeout_s: int) -> SandboxHandle:
        try:
            sbx = Sandbox.connect(sandbox_id, timeout=timeout_s, api_key=self._api_key)
        except (SandboxNotFoundException, TimeoutException) as e:
            raise SandboxGone(str(e)) from e
        return E2BSandbox(sbx)
