"""Checkpoint 3.5 pieces that need no database: presets, the rate limiter, the OAuth client."""

import httpx
import pytest

from tests.fake_github import FakeGitHub, make_private_key
from warden.accounts import permissions
from warden.accounts.presets import PRESETS
from warden.auth.guards import RateLimiter
from warden.config import Settings
from warden.integrations.github_app import GitHubError, GitHubUserClient
from warden.policy import GateContext, evaluate, load_policy


def test_presets_gate_like_the_demo_policy_and_strict_also_asks_before_pushing() -> None:
    ctx = GateContext(bump="major")
    for name in ("standard", "strict"):
        policy = load_policy(PRESETS[name]).policy
        assert evaluate(policy, "git_push", {"branch": "main"}, ctx).outcome == "deny"
        assert evaluate(policy, "write_file", {"path": "test/a.test.ts"}, ctx).outcome == "deny"
        assert evaluate(policy, "open_pr", {"branch": "warden/x"}, ctx).outcome == "ask"
    push = {"branch": "warden/zod-v4"}
    assert evaluate(load_policy(PRESETS["standard"]).policy, "git_push", push, ctx).outcome == (
        "allow"
    )
    strict = evaluate(load_policy(PRESETS["strict"]).policy, "git_push", push, ctx)
    assert (strict.outcome, strict.rule_id) == ("ask", "approve-every-push")


def test_rate_limiter_allows_the_limit_per_window_per_key() -> None:
    rl = RateLimiter()
    assert [rl.allow("1.2.3.4", 3) for _ in range(4)] == [True, True, True, False]
    assert rl.allow("5.6.7.8", 3)  # another client is counted apart
    assert rl.allow("1.2.3.4", 3, window_s=-1.0)  # an expired window starts again


def test_admin_ids_are_parsed_from_a_comma_list() -> None:
    s = Settings.model_validate({"admin_github_ids": "104155306, 7,x"})
    assert s.admin_ids == frozenset({104155306, 7})


def test_oauth_client_reads_pages_and_reports_a_bad_code() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/login/oauth/access_token":
            return httpx.Response(200, json={"error": "bad_verification_code"})
        page = int(request.url.params["page"])
        repos = [{"id": n} for n in range(100 if page == 1 else 7)]
        return httpx.Response(200, json={"repositories": repos})

    client = GitHubUserClient(
        "Iv1.x",
        "s",
        api_url="https://api.gh",
        oauth_url="https://gh",
        http=httpx.Client(transport=httpx.MockTransport(handler)),
    )
    assert client.authorize_url("st").startswith("https://gh/login/oauth/authorize?client_id=Iv1.x")
    assert len(client.installation_repos("t", 1)) == 107  # two pages
    with pytest.raises(GitHubError, match="bad_verification_code"):
        client.exchange_code("reused")
    with pytest.raises(RuntimeError, match="GITHUB_APP_CLIENT_ID"):
        GitHubUserClient.from_settings(Settings.model_validate({}))


def test_collaborator_role_reads_github_and_only_write_or_more_may_decide() -> None:
    gh = FakeGitHub("dev/app")
    gh.roles.update({"boss": "admin", "lead": "maintain", "dev": "write", "qa": "triage"})
    repo = gh.app(make_private_key()).repo("dev/app", 1)
    assert [repo.collaborator_role(u) for u in ("boss", "lead", "dev", "qa", "guest")] == [
        "admin",
        "maintain",
        "write",
        "triage",
        "read",
    ]
    assert {"admin", "maintain", "write"} == permissions.DECIDERS


def test_decisions_always_ask_again_while_pages_use_a_short_cache() -> None:
    answers = ["write", "read"]
    calls: list[str] = []

    def lookup(login: str, repo: str, installation: int) -> str:
        calls.append(login)
        return answers[len(calls) - 1]

    permissions.set_role_lookup(lookup)
    try:
        assert permissions.may_decide("dev", "dev/app", 1, fresh=False)  # asks: write
        assert permissions.may_decide("dev", "dev/app", 1, fresh=False)  # cached for the page
        assert not permissions.may_decide("dev", "dev/app", 1, fresh=True)  # demoted: asks again
        assert calls == ["dev", "dev"]
    finally:
        permissions.set_role_lookup(None)
