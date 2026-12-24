"""Tool plumbing shared by the fake tools (now) and the real sandbox/GitHub tools (Phase 3)."""

from collections.abc import Callable
from contextvars import ContextVar
from typing import Any, Protocol, runtime_checkable

from pydantic import BaseModel


class ToolResult(BaseModel):
    ok: bool
    output: str
    # True when a side-effecting call with this idempotency key already ran and its earlier
    # result was returned instead of running it again.
    replayed: bool = False
    # Set by wait_for_ci: the pushed commit whose CI result the workflow must wait for.
    wait_for: str | None = None


class ToolError(Exception):
    """A tool call failed in a way the agent should see (bad path, missing PR, ...)."""


class ToolBackend(Protocol):
    """Executes validated tool calls. Side-effecting tools must honour the idempotency key:
    the same key twice applies the effect once and returns the first result."""

    def execute(self, name: str, args: BaseModel, idempotency_key: str | None) -> ToolResult: ...

    def policy_text(self) -> str | None:
        """`.warden/policy.yaml` from the default branch (never the working tree), or None."""
        ...

    def changed_files(self) -> list[str]:
        """Working-tree paths that differ from the default branch (added, edited, removed)."""
        ...

    def close(self) -> None:
        """Release resources when the job finishes (kill the sandbox). Safe to call twice."""
        ...


# Backend per job: registered explicitly (tests), or built on demand by a factory. A factory is
# what a process recovering someone else's jobs needs (chaos worker now, real backends in Phase 3).
@runtime_checkable
class CiLookup(Protocol):
    """A backend that can read a commit's CI result from the forge directly (D-24 fallback)."""

    def ci_conclusion(self, sha: str) -> dict[str, Any] | None: ...


@runtime_checkable
class DiffSource(Protocol):
    """A backend that can show the job's whole change as a diff (D-28 review)."""

    def review_diff(self) -> str: ...


@runtime_checkable
class FlaggedLines(Protocol):
    """A backend that can tell which flagged lines the job has not changed (D-36 push hold)."""

    def unchanged_lines(self, flagged: list[tuple[str, str]]) -> list[tuple[str, str]]: ...


@runtime_checkable
class GreenState(Protocol):
    """A backend that keeps the job's last working state (D-42) and can restore it: returns how
    many files that state has, 0 when there is none."""

    def restore_green(self) -> int: ...


@runtime_checkable
class Rewind(Protocol):
    """A backend that can show the files this job wrote and put an earlier set back (D-59)."""

    def written_files(self) -> dict[str, str]: ...

    def rewind(self, files: dict[str, str]) -> None: ...


@runtime_checkable
class Delivery(Protocol):
    """A backend whose job must end in a pull request (D-41): whether one is open, and whether the
    pushed work is proven (last tests passed, nothing changed since the push, CI passed on it),
    which is what a repository whose policy denies open_pr accepts instead (D-47 amendment)."""

    def delivered(self) -> bool: ...

    def working(self) -> bool: ...


@runtime_checkable
class PrReadiness(Protocol):
    """A backend that knows whether open_pr would be refused anyway (D-60): why, or None. Asked
    before a person is: "do the tests pass" is not a question for an approval."""

    def pr_blocked(self, branch: str) -> str | None: ...


@runtime_checkable
class ApprovalNotifier(Protocol):
    """A backend that can tell the people who decide (3.6): one comment on the Renovate PR per
    approval, linking to the job page. Idempotent under the key; failures never block the job."""

    def notify_approval(self, key: str, summary: str, job_url: str) -> None: ...


@runtime_checkable
class BehaviourSnapshot(Protocol):
    """A backend that can rerun the job's behaviour probes (D-40 push hold): "" when every probe
    behaves as on the old version or the job has no snapshot, else what still differs."""

    def behaviour_left(self) -> str: ...


@runtime_checkable
class GroupView(Protocol):
    """A backend that can show the current lines around work-order items (D-37 item phase):
    {path: [(code, line), ...]} -> numbered excerpts per file."""

    def group_view(self, anchors: dict[str, list[tuple[str, int]]]) -> str: ...


class JobStats(BaseModel):
    """The job's usage so far, visible to a backend while a tool runs (the PR body reports it)."""

    steps: int = 0
    llm_requests: int = 0
    tokens: int = 0
    items: str = ""  # D-37: "9 of 12 work-order groups resolved item by item"


job_stats: ContextVar[JobStats | None] = ContextVar("job_stats", default=None)

_backends: dict[str, ToolBackend] = {}
_factory: Callable[[str], ToolBackend] | None = None


def set_backend(job_id: str, backend: ToolBackend) -> None:
    _backends[job_id] = backend


def clear_backend(job_id: str) -> None:
    _backends.pop(job_id, None)


def set_backend_factory(factory: Callable[[str], ToolBackend] | None) -> None:
    global _factory
    _factory = factory


def get_backend(job_id: str) -> ToolBackend:
    backend = _backends.get(job_id)
    if backend is not None:
        return backend
    if _factory is not None:
        return _factory(job_id)
    raise RuntimeError(f"no tool backend registered for job {job_id}")
