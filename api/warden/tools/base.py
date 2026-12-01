"""Tool plumbing shared by the fake tools (now) and the real sandbox/GitHub tools (Phase 3)."""

from typing import Protocol

from pydantic import BaseModel


class ToolResult(BaseModel):
    ok: bool
    output: str
    # True when a side-effecting call with this idempotency key already ran and its earlier
    # result was returned instead of running it again.
    replayed: bool = False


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


# Backend per job. Fake repos are registered by tests; Phase 3 builds real backends from job input.
_backends: dict[str, ToolBackend] = {}


def set_backend(job_id: str, backend: ToolBackend) -> None:
    _backends[job_id] = backend


def clear_backend(job_id: str) -> None:
    _backends.pop(job_id, None)


def get_backend(job_id: str) -> ToolBackend:
    try:
        return _backends[job_id]
    except KeyError:
        raise RuntimeError(f"no tool backend registered for job {job_id}") from None
