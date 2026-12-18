"""Webhook security, routing and the trigger rule (3.3). No database, no DBOS: routing goes through
a recording stand-in for the DBOS actions; HTTP goes through the ASGI app without its lifespan."""

import asyncio
import hashlib
import hmac
import time
from collections.abc import Iterator
from typing import Any

import httpx
import pytest

from tests.fake_github import FakeGitHub, make_private_key
from tests.github_payloads import (
    RENOVATE_SHA,
    REPO,
    ci_result,
    failing_renovate_suite,
    load,
    renovate_pull,
    signed,
)
from warden.config import Settings, get_settings
from warden.integrations.github_app import GitHubApp
from warden.main import app
from warden.upgrade.trigger import parse_renovate_pr, upgrade_job_id
from warden.upgrade.workflow import UpgradeTrigger
from warden.webhooks.github import route_event, verify_signature

SECRET = "s" * 40


class Recorder:
    def __init__(self, pushed: dict[str, str] | None = None) -> None:
        self.pushed = pushed or {}
        self.started: list[tuple[str, UpgradeTrigger]] = []
        self.resolved: list[tuple[str, str, dict[str, Any], str]] = []
        self.enabled: set[str] = set()
        self.installs: list[tuple[str, str, frozenset[str]]] = []

    def job_for_commit(self, sha: str) -> str | None:
        return self.pushed.get(sha)

    def resolve_ci(self, job_id: str, sha: str, message: dict[str, Any], dedupe_key: str) -> None:
        self.resolved.append((job_id, sha, message, dedupe_key))

    def start_upgrade(self, job_id: str, trigger: UpgradeTrigger) -> None:
        self.started.append((job_id, trigger))

    def repo_enabled(self, full_name: str) -> bool:
        return full_name in self.enabled

    def installation_changed(
        self, event: str, payload: dict[str, Any], enable: frozenset[str]
    ) -> dict[str, Any]:
        self.installs.append((event, str(payload.get("action")), enable))
        return {"result": "installation_synced"}


def _settings(**values: object) -> Settings:
    base: dict[str, object] = {"database_url": "postgresql://x/y", "repo_allowlist": REPO}
    return Settings.model_validate(base | values)


# --- signature --------------------------------------------------------------------------------


def test_signature_verification() -> None:
    body, headers = signed(SECRET, {"zen": "hi"}, "ping")
    good = headers["X-Hub-Signature-256"]
    assert verify_signature(SECRET, body, good)
    assert not verify_signature(SECRET, body + b" ", good)  # body changed
    assert not verify_signature("other-secret", body, good)  # wrong secret
    assert not verify_signature(SECRET, body, None)  # unsigned
    assert not verify_signature(SECRET, body, good.removeprefix("sha256="))  # no scheme
    assert not verify_signature(SECRET, body, "sha1=" + good[7:])


def _post(body: bytes, headers: dict[str, str]) -> httpx.Response:
    async def go() -> httpx.Response:
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as c:
            return await c.post("/webhooks/github", content=body, headers=headers)

    return asyncio.run(go())


@pytest.fixture
def configured(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    monkeypatch.setenv("GITHUB_WEBHOOK_SECRET", SECRET)
    monkeypatch.setenv("REPO_ALLOWLIST", REPO)
    monkeypatch.setenv("WARDEN_API_KEY", "k" * 40)  # the bearer key must not be needed here
    get_settings.cache_clear()
    yield
    get_settings.cache_clear()


def test_endpoint_rejects_unsigned_and_forged_requests(configured: None) -> None:
    body, headers = signed(SECRET, {"zen": "hi"}, "ping")
    assert _post(body, headers).status_code == 202
    assert _post(body, {**headers, "X-Hub-Signature-256": "sha256=" + "0" * 64}).status_code == 401
    unsigned = {k: v for k, v in headers.items() if k != "X-Hub-Signature-256"}
    assert _post(body, unsigned).status_code == 401
    forged_body, forged = signed("attacker-secret", {"zen": "hi"}, "ping")
    assert _post(forged_body, forged).status_code == 401


def test_endpoint_refuses_everything_without_a_configured_secret(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("GITHUB_WEBHOOK_SECRET", raising=False)
    monkeypatch.setenv("GITHUB_WEBHOOK_SECRET", "")
    get_settings.cache_clear()
    body, headers = signed("", {"zen": "hi"}, "ping")
    assert _post(body, headers).status_code == 503
    get_settings.cache_clear()


def test_endpoint_rejects_signed_non_json(configured: None) -> None:
    bad = b"not json"
    _, headers = signed(SECRET, {}, "ping")
    headers["X-Hub-Signature-256"] = (
        "sha256=" + hmac.new(SECRET.encode(), bad, hashlib.sha256).hexdigest()
    )
    assert _post(bad, headers).status_code == 400


def test_endpoint_ignores_repos_outside_the_allowlist(configured: None) -> None:
    payload = failing_renovate_suite()
    payload["repository"]["full_name"] = "someone/else"
    body, headers = signed(SECRET, payload, "check_suite")
    r = _post(body, headers)
    assert r.status_code == 202
    assert r.json() == {"result": "ignored", "why": "someone/else is not enabled"}


# --- routing ----------------------------------------------------------------------------------


def test_failing_renovate_suite_starts_one_deterministic_job() -> None:
    rec = Recorder()
    first = route_event("check_suite", failing_renovate_suite(), _settings(), rec)
    again = route_event("check_suite", failing_renovate_suite(), _settings(), rec)  # redelivery
    expected = upgrade_job_id(REPO, 1, RENOVATE_SHA)
    assert first == again == {"result": "upgrade_started", "job_ids": [expected]}
    # Both deliveries map to the same workflow ID; DBOS starts it once (integration test).
    assert [job for job, _ in rec.started] == [expected, expected]
    trigger = rec.started[0][1]
    assert trigger.model_dump() == {
        "repo": REPO,
        "installation_id": 188521576,  # from the real delivery
        "pr_number": 1,
        "head_sha": RENOVATE_SHA,
        "head_ref": "renovate/zod-4.x",
    }


@pytest.mark.parametrize(
    ("payload", "why"),
    [
        (load("real_check_suite_completed.json"), "github-actions check suite success"),
        (
            failing_renovate_suite(branch="feature/x"),
            "failing suite, but not on a Renovate or Dependabot PR",
        ),
        (
            ci_result("b" * 40, "renovate/zod-4.x", "failure", app="other-ci"),
            "other-ci check suite failure",
        ),
    ],
)
def test_other_suites_are_ignored(payload: dict[str, Any], why: str) -> None:
    rec = Recorder()
    assert route_event("check_suite", payload, _settings(), rec) == {
        "result": "ignored",
        "why": why,
    }
    assert rec.started == []


def test_the_real_installation_delivery_is_synced_and_ping_answers() -> None:
    rec = Recorder()
    out = route_event("installation", load("real_installation_created.json"), _settings(), rec)
    assert out == {"result": "installation_synced"}
    assert rec.installs == [("installation", "created", frozenset({REPO.lower()}))]
    assert route_event("ping", {"zen": "x"}, _settings(), rec) == {"result": "pong"}


def test_a_repo_enabled_by_its_owner_is_handled_without_the_allowlist() -> None:
    rec = Recorder()
    payload = failing_renovate_suite()
    off = route_event("check_suite", payload, _settings(repo_allowlist=""), rec)
    assert off == {"result": "ignored", "why": f"{REPO} is not enabled"}
    rec.enabled.add(REPO)
    on = route_event("check_suite", payload, _settings(repo_allowlist=""), rec)
    assert on["result"] == "upgrade_started"


def test_ci_result_for_a_pushed_commit_goes_to_the_waiting_job() -> None:
    sha = "c" * 40
    rec = Recorder(pushed={sha: "job-1"})
    out = route_event("check_suite", ci_result(sha, "warden/zod-v4", suite_id=77), _settings(), rec)
    assert out == {"result": "ci_delivered", "job_id": "job-1", "conclusion": "success"}
    (job, got_sha, message, dedupe) = rec.resolved[0]
    assert (job, got_sha, dedupe) == ("job-1", sha, "ci:77")
    assert message == {"sha": sha, "conclusion": "success", "repo": REPO, "app": "github-actions"}
    other = route_event(
        "check_suite", ci_result(sha, "warden/zod-v4", app="other"), _settings(), rec
    )
    assert other["result"] == "ignored" and len(rec.resolved) == 1


# --- trigger rule ------------------------------------------------------------------------------


def test_renovate_major_bump_is_recognised() -> None:
    bump = parse_renovate_pr(renovate_pull())
    assert bump is not None and bump.major
    assert bump.summary == "zod 3.25.76 -> 4.6.7"
    assert bump.slug == "zod-v4"


def test_minor_bumps_and_other_authors_are_not_triggers() -> None:
    minor = renovate_pull(
        title="Update dependency zod to v3.25.80",
        body="| Package | Change |\n|---|---|\n| [zod](x) | [`3.25.76` -> `3.25.80`](y) |",
    )
    bump = parse_renovate_pr(minor)
    assert bump is not None and not bump.major
    assert parse_renovate_pr(renovate_pull(user={"login": "someone"})) is None
    assert parse_renovate_pr(renovate_pull(head={"ref": "feature/zod", "sha": "x"})) is None


def test_title_fallback_and_grouped_updates() -> None:
    from_title = parse_renovate_pr(renovate_pull(body=""))  # "to v4"
    assert from_title is not None and from_title.major
    grouped = renovate_pull(
        title="Update express (major)",
        body="| [express](a) | [`4.22.3` -> `5.3.0`](b) |\n"
        "| [@types/express](c) | [`4.17.25` -> `5.0.6`](d) |",
    )
    bump = parse_renovate_pr(grouped)
    assert bump is not None and bump.major and len(bump.changes) == 2
    assert bump.slug == "express-v5"


def test_job_ids_are_deterministic_short_and_distinct() -> None:
    a = upgrade_job_id(REPO, 1, RENOVATE_SHA)
    assert a == upgrade_job_id(REPO, 1, RENOVATE_SHA)
    assert a != upgrade_job_id(REPO, 1, "b" * 40)  # new commit, new job
    assert a != upgrade_job_id("other/warden-demo-zod", 1, RENOVATE_SHA)  # same name, other owner
    long = upgrade_job_id("o/" + "x" * 200, 99999, RENOVATE_SHA)
    assert len(long) <= 64 and len(a) <= 64


# --- GitHub App tokens --------------------------------------------------------------------------


def test_installation_tokens_are_cached_and_refreshed() -> None:
    now = [time.time()]
    fake = FakeGitHub(REPO, pulls={1: renovate_pull()}, clock=lambda: now[0])
    gh = GitHubApp(
        "12345",
        make_private_key(),
        api_url="https://api.github.test",
        http=httpx.Client(transport=httpx.MockTransport(fake.handle)),
        clock=lambda: now[0],
    )
    client = gh.repo(REPO, 188521576)
    client.get_pull(1)
    client.get_pull(1)
    assert fake.tokens_issued == 1  # cached
    now[0] += 3600 - 200  # inside the 5-minute refresh margin
    client.get_pull(1)
    assert fake.tokens_issued == 2
    fake.fail_next_with_401 = True  # revoked early: one forced refresh, then success
    assert client.get_pull(1)["number"] == 1
    assert fake.tokens_issued == 3
