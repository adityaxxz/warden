"""Sign-in, sessions and repos (Checkpoint 3.5) against a fake GitHub (httpx MockTransport).

Real Postgres; the API in-process over ASGI (https base URL, so Secure cookies round-trip).
"""

import asyncio
import secrets
import time
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from typing import Any
from urllib.parse import parse_qs, urlparse

import httpx
import pytest
from sqlalchemy import update

from tests.github_payloads import load
from warden.accounts import store
from warden.auth import sessions
from warden.auth.guards import limiter
from warden.auth.routes import set_user_client
from warden.config import get_settings
from warden.db.models import UserSession
from warden.db.session import new_session
from warden.integrations.github_app import GitHubUserClient
from warden.main import app
from warden.webhooks.github import DbosActions, route_event

ORIGIN = "https://warden.example"


class FakeGitHub:
    """Just the user-OAuth endpoints, with one installation of two public repos and a private
    one. IDs are fresh per test, so reruns against the same database never collide."""

    def __init__(self) -> None:
        base = 10**9 + secrets.randbelow(10**9)
        self.user_id = base
        self.installation = base + 1
        self.repos: list[dict[str, Any]] = [
            {"id": base + 10, "full_name": f"dev{base}/public-a", "private": False},
            {"id": base + 11, "full_name": f"dev{base}/public-b", "private": False},
            {"id": base + 12, "full_name": f"dev{base}/secret", "private": True},
        ]
        self.codes = {"good"}
        self.calls: list[str] = []

    def handler(self, request: httpx.Request) -> httpx.Response:
        path = request.url.path
        self.calls.append(f"{request.method} {path}")
        if path == "/login/oauth/access_token":
            code = parse_qs(request.content.decode())["code"][0]
            if code in self.codes:
                return httpx.Response(
                    200, json={"access_token": "gho_user", "token_type": "bearer"}
                )
            return httpx.Response(200, json={"error": "bad_verification_code"})
        if request.headers.get("authorization") != "Bearer gho_user":
            return httpx.Response(401, json={"message": "Bad credentials"})
        if path == "/user":
            return httpx.Response(
                200, json={"id": self.user_id, "login": f"dev{self.user_id}", "avatar_url": "a"}
            )
        if path == "/user/installations":
            inst = {
                "id": self.installation,
                "account": {"login": f"dev{self.user_id}", "type": "User"},
                "suspended_at": None,
            }
            return httpx.Response(200, json={"total_count": 1, "installations": [inst]})
        if path == f"/user/installations/{self.installation}/repositories":
            return httpx.Response(200, json={"total_count": 3, "repositories": self.repos})
        return httpx.Response(404, json={"message": "Not Found"})


@pytest.fixture
def gh(monkeypatch: pytest.MonkeyPatch) -> Iterator[FakeGitHub]:
    fake = FakeGitHub()
    monkeypatch.setenv("DASHBOARD_ORIGIN", ORIGIN)
    monkeypatch.setenv("REPO_ALLOWLIST", "")
    get_settings.cache_clear()
    http = httpx.Client(transport=httpx.MockTransport(fake.handler))
    set_user_client(
        GitHubUserClient(
            "Iv1.test", "secret", api_url="https://api.gh", oauth_url="https://gh", http=http
        )
    )
    limiter.reset()
    yield fake
    set_user_client(None)
    get_settings.cache_clear()


def _call(
    method: str, path: str, *, cookies: dict[str, str] | None = None, **kw: Any
) -> httpx.Response:
    async def go() -> httpx.Response:
        transport = httpx.ASGITransport(app=app)  # no lifespan: the API's DB access is enough
        async with httpx.AsyncClient(
            transport=transport, base_url="https://api.test", cookies=cookies
        ) as c:
            return await c.request(method, path, **kw)

    return asyncio.run(go())


def _sign_in(gh: FakeGitHub, **params: Any) -> httpx.Response:
    login = _call("GET", "/auth/github/login")
    state = login.cookies[sessions.STATE_COOKIE]
    query = {"code": "good", "state": state} | params
    return _call(
        "GET", "/auth/github/callback", params=query, cookies={sessions.STATE_COOKIE: state}
    )


def _session(r: httpx.Response) -> dict[str, str]:
    return {sessions.COOKIE: r.cookies[sessions.COOKIE]}


def test_login_redirects_to_github_with_a_state_kept_in_a_cookie(gh: FakeGitHub) -> None:
    r = _call("GET", "/auth/github/login")
    assert r.status_code == 302
    target = urlparse(r.headers["location"])
    assert (target.netloc, target.path) == ("gh", "/login/oauth/authorize")
    query = parse_qs(target.query)
    assert query["client_id"] == ["Iv1.test"]
    assert query["state"] == [r.cookies[sessions.STATE_COOKIE]]
    cookie = r.headers["set-cookie"].lower()
    assert "httponly" in cookie and "samesite=lax" in cookie and "path=/auth" in cookie


def test_callback_creates_an_account_a_session_and_the_installation_repos(gh: FakeGitHub) -> None:
    r = _sign_in(gh)
    assert r.status_code == 302 and r.headers["location"] == f"{ORIGIN}/repos"
    cookie = next(h for h in r.headers.get_list("set-cookie") if h.startswith("warden_session="))
    assert all(flag in cookie.lower() for flag in ("httponly", "secure", "samesite=lax"))
    raw = r.cookies[sessions.COOKIE]
    assert len(raw) >= 40  # 32 random bytes, URL-safe

    me = _call("GET", "/me", cookies=_session(r)).json()
    assert me["login"] == f"dev{gh.user_id}" and me["installations"] == 1
    # D-32: sign-ups are open by default, so a new account starts allowed
    assert (me["role"], me["beta_status"], me["is_admin"]) == ("user", "allowed", False)
    repos = _call("GET", "/repos", cookies=_session(r)).json()["repos"]
    assert [(x["full_name"].split("/")[1], x["private"], x["enabled"]) for x in repos] == [
        ("public-a", False, False),
        ("public-b", False, False),
        ("secret", True, False),
    ]
    with new_session() as s:  # only the hash is stored, never the session ID or the GitHub token
        stored = s.get(UserSession, sessions._hash(raw))  # pyright: ignore[reportPrivateUsage]
    assert stored is not None and stored.account_id == me["id"]


def test_a_spoofed_installation_id_or_a_wrong_state_is_refused(gh: FakeGitHub) -> None:
    spoofed = _call(
        "GET",
        "/auth/github/callback",
        params={"code": "good", "installation_id": 999, "setup_action": "install"},
    )
    assert spoofed.status_code == 403 and sessions.COOKIE not in spoofed.cookies
    own = _call(
        "GET",
        "/auth/github/callback",
        params={"code": "good", "installation_id": gh.installation, "setup_action": "install"},
    )
    assert own.status_code == 302  # the install flow comes back without state: accepted
    wrong = _call(
        "GET",
        "/auth/github/callback",
        params={"code": "good", "state": "forged"},
        cookies={sessions.STATE_COOKIE: "real"},
    )
    assert wrong.status_code == 400
    assert _call("GET", "/auth/github/callback", params={"code": "good"}).status_code == 400
    bad_code = _sign_in(gh, code="reused")
    assert bad_code.status_code == 502


def test_unknown_or_expired_sessions_get_401_and_logout_ends_one(gh: FakeGitHub) -> None:
    assert _call("GET", "/me").status_code == 401
    assert _call("GET", "/me", cookies={sessions.COOKIE: "nonsense"}).status_code == 401
    r = _sign_in(gh)
    raw = r.cookies[sessions.COOKIE]
    with new_session() as s, s.begin():
        s.execute(
            update(UserSession)
            .where(UserSession.id_hash == sessions._hash(raw))  # pyright: ignore[reportPrivateUsage]
            .values(expires_at=datetime.now(UTC) - timedelta(seconds=1))
        )
    assert _call("GET", "/me", cookies=_session(r)).status_code == 401

    live = _sign_in(gh)
    assert _call("GET", "/me", cookies=_session(live)).status_code == 200
    out = _call("POST", "/auth/logout", cookies=_session(live), headers={"Origin": ORIGIN})
    assert out.status_code == 204
    assert _call("GET", "/me", cookies=_session(live)).status_code == 401


def test_repo_changes_need_the_dashboard_origin_beta_access_and_a_public_repo(
    gh: FakeGitHub, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv(
        "SIGNUPS_OPEN", "false"
    )  # D-32: the switch puts new accounts on the waitlist
    get_settings.cache_clear()
    r = _sign_in(gh)
    cookies = _session(r)
    public, secret = gh.repos[0]["id"], gh.repos[2]["id"]
    ok = {"Origin": ORIGIN}

    def patch(repo: int, body: dict[str, Any], headers: dict[str, str] = ok) -> httpx.Response:
        return _call("PATCH", f"/repos/{repo}", cookies=cookies, json=body, headers=headers)

    assert patch(public, {"enabled": True}, {"Origin": "https://evil.example"}).status_code == 403
    assert patch(public, {"enabled": True}, {}).status_code == 403  # no Origin at all
    waitlisted = patch(public, {"enabled": True})
    assert waitlisted.status_code == 403 and "waitlist" in waitlisted.json()["detail"]

    monkeypatch.setenv("ADMIN_GITHUB_IDS", str(gh.user_id))  # admins are allowed in the beta
    get_settings.cache_clear()
    cookies = _session(_sign_in(gh))
    private = patch(secret, {"enabled": True})
    assert (
        private.status_code == 422 and "Private repos can't be enabled" in private.json()["detail"]
    )
    on = patch(public, {"enabled": True, "preset": "strict"})
    assert on.status_code == 200 and (on.json()["enabled"], on.json()["preset"]) == (True, "strict")
    assert patch(public, {"preset": "lenient"}).status_code == 422  # not a preset
    assert patch(public, {"owner": "me"}).status_code == 422  # unknown field
    assert patch(10**15, {"enabled": True}).status_code == 404

    other = FakeGitHub()  # a second user cannot see or touch the first one's repos
    set_user_client(
        GitHubUserClient(
            "Iv1.test",
            "secret",
            api_url="https://api.gh",
            oauth_url="https://gh",
            http=httpx.Client(transport=httpx.MockTransport(other.handler)),
        )
    )
    theirs = _session(_sign_in(other))
    assert (
        _call(
            "PATCH", f"/repos/{public}", cookies=theirs, json={"enabled": False}, headers=ok
        ).status_code
        == 404
    )
    assert public not in {x["id"] for x in _call("GET", "/repos", cookies=theirs).json()["repos"]}
    assert store.enabled_repo(gh.repos[0]["full_name"]) is not None  # still on


def test_allowlisted_repos_start_enabled_and_the_rate_limit_holds(
    gh: FakeGitHub, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("REPO_ALLOWLIST", gh.repos[1]["full_name"])
    monkeypatch.setenv("AUTH_RATE_LIMIT_PER_MINUTE", "4")
    get_settings.cache_clear()
    repos = _call("GET", "/repos", cookies=_session(_sign_in(gh))).json()["repos"]
    assert [x["enabled"] for x in repos] == [False, True, False]  # the demo repos stay on
    codes = [_call("GET", "/auth/github/login").status_code for _ in range(4)]
    assert codes[-1] == 429


def test_installation_webhooks_keep_repos_in_sync_and_an_uninstall_cleans_up(
    gh: FakeGitHub, dbos_runtime: None
) -> None:
    payload = load("real_installation_created.json")
    iid = gh.installation
    payload["installation"]["id"] = iid
    for n, r in enumerate(payload["repositories"]):
        r["id"] = gh.user_id + 100 + n
        r["full_name"] = f"dev{gh.user_id}/{r['name']}"
    settings = get_settings()
    out = route_event("installation", payload, settings, DbosActions())
    assert out == {"result": "installation_synced", "installation": iid, "action": "created"}
    assert len(store.installation_repo_names(iid)) == 3

    gone = payload["repositories"][0]
    changed = {
        "action": "removed",
        "installation": payload["installation"],
        "repositories_added": [
            {"id": gh.user_id + 200, "full_name": f"dev{gh.user_id}/new", "private": False}
        ],
        "repositories_removed": [{"id": gone["id"], "full_name": gone["full_name"]}],
    }
    synced = route_event("installation_repositories", changed, settings, DbosActions())
    assert (synced["added"], synced["removed"]) == (1, 1)
    names = store.installation_repo_names(iid)
    assert gone["full_name"] not in names and f"dev{gh.user_id}/new" in names

    suspend = {"action": "suspend", "installation": payload["installation"]}
    assert (
        route_event("installation", suspend, settings, DbosActions())["result"]
        == "installation_suspended"
    )

    deleted = {"action": "deleted", "installation": payload["installation"]}
    assert route_event("installation", deleted, settings, DbosActions())["result"] == (
        "installation_cleanup_started"
    )
    deadline = time.time() + 20
    while store.installation_repo_names(iid) and time.time() < deadline:
        time.sleep(0.2)
    assert store.installation_repo_names(iid) == []
