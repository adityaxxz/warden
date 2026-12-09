"""Per-file diff preview for the job page (Checkpoint 3.7): the job's files against the Renovate
PR's head commit, which is what the job started from. Originals are read through the GitHub client
as the app; the full diff is the fix PR on GitHub."""

import difflib

from pydantic import BaseModel

from warden.accounts.jobs import JobFiles

MAX_LINES = 400


class FileDiff(BaseModel):
    path: str
    status: str  # modified | added
    diff: str  # unified diff, at most MAX_LINES lines
    truncated: bool


def _original(files: JobFiles, path: str) -> str | None:
    # Imported here: warden.upgrade imports the accounts store, so a top-level import would cycle.
    from warden.upgrade.workflow import github_app

    return github_app().repo(files.repo, files.installation_id).file_text(path, files.head_sha)


def file_diffs(files: JobFiles) -> list[FileDiff]:
    out: list[FileDiff] = []
    for path in sorted(files.files):
        before = _original(files, path)
        lines = list(
            difflib.unified_diff(
                (before or "").splitlines(),
                files.files[path].splitlines(),
                f"a/{path}" if before is not None else "/dev/null",
                f"b/{path}",
                lineterm="",
            )
        )
        if not lines:
            continue  # rewritten back to the original
        out.append(
            FileDiff(
                path=path,
                status="modified" if before is not None else "added",
                diff="\n".join(lines[:MAX_LINES]),
                truncated=len(lines) > MAX_LINES,
            )
        )
    return out
