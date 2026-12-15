"""Start another attempt of an upgrade-quality run: put an empty commit on top of a PR branch.

    python evals/runner/new_attempt.py <owner/repo> <branch> [--dry-run]

Warden's upgrade job ID is derived from the PR's head commit (`upgrade_job_id`), so the same head
never runs twice. A new commit with the same tree and the old head as parent gives the PR a new
head without changing a single file; CI runs on it, fails the same way, and its check_suite webhook
starts a fresh job. Works through the GitHub API with your `gh` login: nothing is cloned or run
locally. Use only on the eval forks and demo repos (developer-approved, 2026-12-14).
"""

import argparse
import json
import subprocess
import sys

ALLOWED_PREFIXES = ("adityaxxz/warden-eval-", "adityaxxz/warden-demo-")


def gh(*args: str, body: dict[str, object] | None = None) -> dict[str, object]:
    cmd = ["gh", "api", *args]
    if body is not None:
        cmd += ["--input", "-"]
    out = subprocess.run(  # noqa: S603
        cmd, input=json.dumps(body) if body else None, capture_output=True, text=True, check=True
    )
    return json.loads(out.stdout)


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("repo")
    parser.add_argument("branch")
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args()
    if not args.repo.startswith(ALLOWED_PREFIXES):
        sys.exit(f"refusing: {args.repo} is not an eval fork or demo repo")

    ref = gh(f"repos/{args.repo}/git/ref/heads/{args.branch}")
    head = str(ref["object"]["sha"])  # type: ignore[index]
    commit = gh(f"repos/{args.repo}/git/commits/{head}")
    tree = str(commit["tree"]["sha"])  # type: ignore[index]
    message = f"Eval: new attempt (empty commit, same files as {head[:7]})"
    print(f"{args.repo} {args.branch}: head {head[:7]}, tree {tree[:7]}")
    if args.dry_run:
        print(f"dry run: would commit '{message}' on top of {head[:7]}")
        return
    new = gh(
        f"repos/{args.repo}/git/commits",
        body={"message": message, "tree": tree, "parents": [head]},
    )
    gh(
        "-X", "PATCH", f"repos/{args.repo}/git/refs/heads/{args.branch}",
        body={"sha": new["sha"], "force": False},
    )  # fmt: skip
    print(f"new head {str(new['sha'])[:7]}: CI will run and fail; its webhook starts a new job")


if __name__ == "__main__":
    main()
