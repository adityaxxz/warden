"""E2B wrapper (D-07) with the SDK stubbed: no network, no credit. Proves the no-secrets rule and
the exception translation."""

from typing import Any, ClassVar

import pytest
from e2b import CommandExitException
from e2b.exceptions import (
    FileNotFoundException,
    SandboxNotFoundException,
    SandboxNotRunningException,
    TimeoutException,
)

from warden.integrations import e2b_sandbox as w
from warden.tools.sandbox import RepoSpec, output_tail, safe_path


class _Commands:
    def __init__(self) -> None:
        self.calls: list[dict[str, Any]] = []
        self.raise_: Exception | None = None

    def run(self, cmd: str, **kwargs: Any) -> Any:
        self.calls.append({"cmd": cmd, **kwargs})
        if self.raise_:
            raise self.raise_
        return CommandExitException(stderr="", stdout="ok", exit_code=0, error=None)


class _Files:
    def __init__(self) -> None:
        self.raise_: Exception | None = None

    def read(self, path: str) -> str:
        if self.raise_:
            raise self.raise_
        return "content"

    def write(self, path: str, data: str) -> None:
        if self.raise_:
            raise self.raise_


class _StubSandbox:
    created: ClassVar[list[dict[str, Any]]] = []

    def __init__(self) -> None:
        self.sandbox_id = "sbx-stub"
        self.commands = _Commands()
        self.files = _Files()

    @classmethod
    def create(cls, **kwargs: Any) -> "_StubSandbox":
        cls.created.append(kwargs)
        return cls()

    @classmethod
    def connect(cls, sandbox_id: str, **kwargs: Any) -> "_StubSandbox":
        if sandbox_id == "dead":
            raise SandboxNotFoundException("gone")
        return cls()


@pytest.fixture
def stub(monkeypatch: pytest.MonkeyPatch) -> type[_StubSandbox]:
    _StubSandbox.created = []
    monkeypatch.setattr(w, "Sandbox", _StubSandbox)
    return _StubSandbox


def test_sandboxes_are_created_without_any_environment(stub: type[_StubSandbox]) -> None:
    w.E2BProvider("e2b_test", template="base").create(timeout_s=900, metadata={"job_id": "j"})
    (kwargs,) = stub.created
    assert "envs" not in kwargs
    assert kwargs["template"] == "base" and kwargs["timeout"] == 900
    assert kwargs["metadata"] == {"job_id": "j"}


def test_commands_get_only_the_fixed_safe_environment(stub: type[_StubSandbox]) -> None:
    sbx = w.E2BProvider("e2b_test").create(timeout_s=60, metadata={})
    out = sbx.run("npm test", cwd="/repo", timeout_s=300)
    assert out == w.CommandOutput(0, "ok", "")
    call = sbx._sbx.commands.calls[0]  # type: ignore[attr-defined]
    assert call["envs"] == w.SAFE_ENV and call["timeout"] == 300 and call["cwd"] == "/repo"
    secretish = ("KEY", "TOKEN", "SECRET", "PASSWORD", "DATABASE")
    assert not any(word in name for name in w.SAFE_ENV for word in secretish)


def test_a_failing_command_is_an_exit_code_not_an_exception(stub: type[_StubSandbox]) -> None:
    sbx = w.E2BProvider("k").create(timeout_s=60, metadata={})
    sbx._sbx.commands.raise_ = CommandExitException(  # type: ignore[attr-defined]
        stderr="boom", stdout="partial", exit_code=1, error=None
    )
    assert sbx.run("npm test") == w.CommandOutput(1, "partial", "boom")


@pytest.mark.parametrize(
    ("exc", "expected"),
    [
        (SandboxNotFoundException("gone"), w.SandboxGone),
        (SandboxNotRunningException("stopped"), w.SandboxGone),
        (TimeoutException("slow"), w.CommandTimeout),
    ],
)
def test_sdk_errors_are_translated(
    stub: type[_StubSandbox], exc: Exception, expected: type[Exception]
) -> None:
    sbx = w.E2BProvider("k").create(timeout_s=60, metadata={})
    sbx._sbx.commands.raise_ = exc  # type: ignore[attr-defined]
    with pytest.raises(expected):
        sbx.run("npm test")


def test_missing_file_and_dead_sandbox(stub: type[_StubSandbox]) -> None:
    provider = w.E2BProvider("k")
    sbx = provider.create(timeout_s=60, metadata={})
    sbx._sbx.files.raise_ = FileNotFoundException("nope")  # type: ignore[attr-defined]
    with pytest.raises(FileNotFoundError):
        sbx.read("/repo/x")
    with pytest.raises(w.SandboxGone):
        provider.connect("dead", timeout_s=60)


@pytest.mark.parametrize(
    "url",
    ["https://gitlab.com/a/b", "https://github.com/a/b;rm -rf /", "git@github.com:a/b.git", ""],
)
def test_repo_url_must_be_a_plain_github_url(url: str) -> None:
    with pytest.raises(ValueError, match="not a GitHub repo URL"):
        RepoSpec(url, "main", "main")


@pytest.mark.parametrize("ref", ["", "-upload-pack=x", "a..b", "/abs", "a b", "x;y", "$(id)"])
def test_refs_with_shell_or_git_tricks_are_rejected(ref: str) -> None:
    with pytest.raises(ValueError, match="invalid ref"):
        RepoSpec("https://github.com/a/b.git", ref, "main")


def test_valid_repo_spec() -> None:
    spec = RepoSpec("https://github.com/adityaxxz/warden-demo-zod.git", "renovate/zod-4.x", "main")
    assert spec.owner_repo == ("adityaxxz", "warden-demo-zod")


def test_safe_path_normalises_and_test_output_keeps_the_tail() -> None:
    assert safe_path("./src\\a.ts") == "src/a.ts"
    long = "x" * 10_000 + "\x1b[31mFAIL end\x1b[0m"
    out = output_tail(long)
    assert out.endswith("FAIL end") and out.startswith("[... ")
