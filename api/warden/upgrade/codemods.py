"""Codemod allowlist (D-27): official or well-known migration tools Warden runs before the agent.

Only commands listed here ever run, pinned to exact versions, inside the job's sandbox (D-07: no
credentials there). The codemod is deterministic and free; the agent then fixes what it left. Its
changes are kept only under `src/` (tests, CI and policy files are never touched by it).
"""

import re
from dataclasses import dataclass


@dataclass(frozen=True)
class Codemod:
    package: str
    from_major: int
    to_major: int
    name: str
    command: tuple[str, ...]


CODEMODS: tuple[Codemod, ...] = (
    Codemod(
        "zod",
        3,
        4,
        "zod-v3-to-v4 (community codemod by nicoespeon)",
        ("npx", "--yes", "zod-v3-to-v4@1.22.5", "tsconfig.json", "-y"),
    ),
    Codemod(
        "express",
        4,
        5,
        "@expressjs/v5-migration-recipe (official Express codemod)",
        (
            "npx",
            "--yes",
            "codemod@1.18.7",
            "@expressjs/v5-migration-recipe",
            "--target",
            "src",
            "--no-interactive",
            "--allow-dirty",
        ),
    ),
)

_CHANGE = re.compile(r"(\S+) [\^~v=]*(\d+)\S* -> [\^~v=]*(\d+)")


def codemod_for(packages: str) -> Codemod | None:
    """The codemod for the job's upgrade, from `upgrade_jobs.packages` ("zod 3.25.76 -> 4.6.7")."""
    changes = {(name, int(a), int(b)) for name, a, b in _CHANGE.findall(packages)}
    for cm in CODEMODS:
        if (cm.package, cm.from_major, cm.to_major) in changes:
            return cm
    return None
