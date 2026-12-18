"""Webhook payloads for tests, derived from REAL deliveries GitHub recorded for warden-adra
(`tests/fixtures/github/real_*.json`, commit author email replaced) so field names and shapes
match production. Only the fields a scenario needs are changed; `renovate_pull_zod_major.json`
mirrors a Renovate PR as the API returns it (the demo repos had no Renovate PR yet when these
were saved). `real_dependabot_pull_*.json` are real Dependabot PRs from public repos (D-54)."""

import copy
import hashlib
import hmac
import json
from functools import cache
from pathlib import Path
from typing import Any

FIXTURES = Path(__file__).parent / "fixtures" / "github"
REPO = "adityaxxz/warden-demo-zod"
RENOVATE_SHA = "a" * 40
RENOVATE_BRANCH = "renovate/zod-4.x"


@cache
def _load(name: str) -> str:
    return (FIXTURES / name).read_text(encoding="utf-8")


def load(name: str) -> dict[str, Any]:
    return json.loads(_load(name))


def failing_renovate_suite(
    sha: str = RENOVATE_SHA, pr: int = 1, branch: str = RENOVATE_BRANCH, suite_id: int = 1001
) -> dict[str, Any]:
    p = load("real_check_suite_completed.json")
    cs = p["check_suite"]
    cs.update(id=suite_id, conclusion="failure", head_branch=branch, head_sha=sha)
    cs["pull_requests"] = [
        {"number": pr, "head": {"ref": branch, "sha": sha}, "base": {"ref": "main"}}
    ]
    return p


def ci_result(
    sha: str,
    branch: str,
    conclusion: str = "success",
    suite_id: int = 2001,
    app: str = "github-actions",
) -> dict[str, Any]:
    p = load("real_check_suite_completed.json")
    p["check_suite"].update(id=suite_id, conclusion=conclusion, head_branch=branch, head_sha=sha)
    p["check_suite"]["app"]["slug"] = app
    return p


def renovate_pull(**overrides: Any) -> dict[str, Any]:
    pr = load("renovate_pull_zod_major.json")
    for key, value in overrides.items():
        pr[key] = copy.deepcopy(value)
    return pr


# D-54: real Dependabot PRs as the API returns them (public repos, owner and repo replaced).
DEPENDABOT_BRANCH = "dependabot/npm_and_yarn/zod-4.6.7"


def dependabot_pull(**overrides: Any) -> dict[str, Any]:
    pr = load("real_dependabot_pull_zod_major.json")
    for key, value in overrides.items():
        pr[key] = copy.deepcopy(value)
    return pr


def dependabot_group_pull(**overrides: Any) -> dict[str, Any]:
    pr = load("real_dependabot_pull_group.json")
    for key, value in overrides.items():
        pr[key] = copy.deepcopy(value)
    return pr


def signed(secret: str, payload: dict[str, Any], event: str) -> tuple[bytes, dict[str, str]]:
    body = json.dumps(payload).encode()
    sig = "sha256=" + hmac.new(secret.encode(), body, hashlib.sha256).hexdigest()
    headers = {
        "X-Hub-Signature-256": sig,
        "X-GitHub-Event": event,
        "X-GitHub-Delivery": hashlib.md5(body).hexdigest(),  # noqa: S324  (fake delivery id)
        "Content-Type": "application/json",
    }
    return body, headers
