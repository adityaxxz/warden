"""Trigger rules (3.3): which webhook starts which upgrade job. Pure functions, unit tested.

A job starts when GitHub Actions reports a failing check suite on a PR from a `renovate/` branch.
The triage step then confirms the PR is Renovate's and the bump is major (the check_suite payload
does not carry the PR author or body). One job per PR head commit: the job ID is derived from
repo, PR number and head SHA, and DBOS ignores a second start with the same ID.
"""

import hashlib
import re
from dataclasses import dataclass
from typing import Any, cast

RENOVATE_LOGIN = "renovate[bot]"
RENOVATE_BRANCH = "renovate/"
CI_APP = "github-actions"
FAILING = frozenset({"failure", "timed_out"})

_ROW = re.compile(r"^\|\s*\[([^\]]+)\][^|]*\|\s*\[?`([^`]+)`\s*(?:->|→)\s*`([^`]+)`", re.MULTILINE)
_TITLE_MAJOR = re.compile(r"(\bto v\d+\s*(\(major\))?\s*$)|\(major\)", re.IGNORECASE)
_MAJOR = re.compile(r"^[\^~v=]*(\d+)")


def as_dict(value: object) -> dict[str, Any]:
    """A JSON object from a payload, or {} for anything else (missing, null, wrong type)."""
    return cast(dict[str, Any], value) if isinstance(value, dict) else {}


def as_list(value: object) -> list[Any]:
    return cast(list[Any], value) if isinstance(value, list) else []


@dataclass(frozen=True)
class PackageChange:
    name: str
    old: str
    new: str

    @property
    def is_major(self) -> bool:
        a, b = _MAJOR.match(self.old), _MAJOR.match(self.new)
        return bool(a and b and a.group(1) != b.group(1))

    def __str__(self) -> str:
        return f"{self.name} {self.old} -> {self.new}"


@dataclass(frozen=True)
class RenovateBump:
    changes: tuple[PackageChange, ...]
    major: bool

    @property
    def summary(self) -> str:
        return "; ".join(str(c) for c in self.changes) or "(versions not listed)"

    @property
    def slug(self) -> str:
        """Branch-safe name, e.g. zod-v4."""
        main = next((c for c in self.changes if c.is_major), None) or (
            self.changes[0] if self.changes else None
        )
        if main is None:
            return "deps-major"
        m = _MAJOR.match(main.new)
        name = re.sub(r"[^a-z0-9]+", "-", main.name.lower()).strip("-")
        return f"{name}-v{m.group(1)}" if m else name


def parse_renovate_pr(pr: dict[str, Any]) -> RenovateBump | None:
    """The bump in a Renovate PR, or None if the PR is not Renovate's."""
    user = as_dict(pr.get("user")).get("login")
    head = str(as_dict(pr.get("head")).get("ref", ""))
    if user != RENOVATE_LOGIN or not head.startswith(RENOVATE_BRANCH):
        return None
    body = str(pr.get("body") or "")
    changes = tuple(PackageChange(n.strip(), o, v) for n, o, v in _ROW.findall(body))
    major = any(c.is_major for c in changes) or bool(_TITLE_MAJOR.search(str(pr.get("title", ""))))
    return RenovateBump(changes, major)


def upgrade_job_id(repo: str, pr_number: int, head_sha: str) -> str:
    """Deterministic, readable, at most 64 characters (jobs.id)."""
    digest = hashlib.sha256(repo.lower().encode()).hexdigest()[:6]
    name = re.sub(r"[^a-z0-9-]+", "-", repo.split("/")[-1].lower())[:24]
    return f"up-{digest}-{name}-{pr_number}-{head_sha[:12]}"


def ci_topic(sha: str) -> str:
    return f"ci:{sha}"


def describe_ci(sha: str, repo: str, message: dict[str, Any] | None, timeout_s: int) -> str:
    """Tool result text for wait_for_ci."""
    if message is None or message.get("pending"):
        return (
            f"no CI result for {sha[:12]} after {timeout_s} s. CI may still be running; "
            "you can call wait_for_ci again or finish with what you know."
        )
    if message.get("no_ci"):
        return (
            f"no GitHub Actions run started for {sha[:12]}: this repository runs CI on pull "
            "requests only, so CI will run when the pull request opens. Your passing run_tests "
            "result is the evidence for now; you may open the pull request."
        )
    conclusion = message.get("conclusion")
    via = "; read from the API, no webhook arrived" if message.get("source") == "api" else ""
    return f"CI {conclusion} on {sha[:12]} (checks: https://github.com/{repo}/commit/{sha}/checks{via})"
