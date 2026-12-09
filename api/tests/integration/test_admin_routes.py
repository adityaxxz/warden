"""Admin Users screen routes (Checkpoint 3.9): admins and the bearer key only, 404 for everyone
else; the account list with activity; allow, waitlist and block; sign out everywhere; the kill
switch from a signed-in session (with the CSRF Origin check)."""

import asyncio
import secrets
from collections.abc import Iterator
from dataclasses import dataclass
from typing import Any

import httpx
import pytest

from warden.accounts import capacity, store
from warden.auth import sessions
from warden.config import get_settings
from warden.main import app

ORIGIN = "https://warden.example"
KEY = "admin-test-key"


@dataclass
class Person:
    id: int
    login: str
    cookies: dict[str, str]


@pytest.fixture(autouse=True)
def env(dbos_runtime: None, monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    monkeypatch.setenv("DASHBOARD_ORIGIN", ORIGIN)
    monkeypatch.setenv("WARDEN_API_KEY", KEY)
    get_settings.cache_clear()
    capacity.set_paused(False, "test")
    yield
    capacity.set_paused(False, "test")
    get_settings.cache_clear()


def _person(tag: str, *, admin: bool = False, status: str = "allowed") -> Person:
    gid = 10**9 + secrets.randbelow(10**9)
    account = store.upsert_account(github_id=gid, login=f"{tag}{gid}", avatar_url="", admin=admin)
    if not admin:
        store.set_beta_status(account.login, status)
    return Person(account.id, account.login, {sessions.COOKIE: sessions.create(account.id, 1)})


def _call(
    method: str, path: str, *, cookies: dict[str, str] | None = None, **kw: Any
) -> httpx.Response:
    async def go() -> httpx.Response:
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="https://api.test", cookies=cookies
        ) as c:
            return await c.request(method, path, **kw)

    return asyncio.run(go())


ORIGIN_OK = {"Origin": ORIGIN}


def test_admin_routes_are_404_for_everyone_but_admins() -> None:
    user = _person("plain")
    target = _person("target")
    for method, path, body in [
        ("GET", "/admin/accounts", None),
        ("PATCH", f"/admin/accounts/{target.id}", {"beta_status": "blocked"}),
        ("POST", f"/admin/accounts/{target.id}/sign-out", None),
        ("GET", "/admin/kill-switch", None),
        ("POST", "/admin/kill-switch", {"paused": True}),
    ]:
        signed_in = _call(method, path, cookies=user.cookies, json=body, headers=ORIGIN_OK)
        anonymous = _call(method, path, json=body)
        wrong_key = _call(method, path, json=body, headers={"Authorization": "Bearer nope"})
        assert (signed_in.status_code, anonymous.status_code, wrong_key.status_code) == (
            404,
            404,
            404,
        ), (method, path)
    assert not capacity.is_paused()
    found = store.find_account(target.login)
    assert found is not None and found.beta_status == "allowed"


def test_the_account_list_shows_status_and_activity() -> None:
    boss = _person("boss", admin=True)
    tester = _person("tester", status="waitlist")
    sessions.create(tester.id, 1)  # a second device: two live sessions
    r = _call("GET", "/admin/accounts", cookies=boss.cookies)
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["paused"] is False and isinstance(body["signups_open"], bool)
    row = next(a for a in body["accounts"] if a["id"] == tester.id)
    assert (row["login"], row["role"], row["beta_status"]) == (tester.login, "user", "waitlist")
    assert (row["active_sessions"], row["installations"], row["enabled_repos"]) == (2, 0, 0)
    assert (row["jobs_today"], row["jobs_total"]) == (0, 0)
    assert row["joined_at"] and row["last_seen_at"]
    assert row["signed_in_now"] is True and row["active_this_week"] is True
    assert "token" not in " ".join(row)  # only what Warden stores
    # the bearer key works too (admin scripts)
    keyed = _call("GET", "/admin/accounts", headers={"Authorization": f"Bearer {KEY}"})
    assert keyed.status_code == 200


def test_an_admin_allows_blocks_and_signs_out_from_the_dashboard() -> None:
    boss = _person("chief", admin=True)
    tester = _person("newbie", status="waitlist")
    path = f"/admin/accounts/{tester.id}"

    no_origin = _call("PATCH", path, cookies=boss.cookies, json={"beta_status": "allowed"})
    assert no_origin.status_code == 403  # the CSRF check still applies to admins
    r = _call(
        "PATCH", path, cookies=boss.cookies, json={"beta_status": "allowed"}, headers=ORIGIN_OK
    )
    assert r.status_code == 200 and r.json()["beta_status"] == "allowed"
    r = _call(
        "PATCH", path, cookies=boss.cookies, json={"beta_status": "blocked"}, headers=ORIGIN_OK
    )
    assert r.json()["beta_status"] == "blocked"
    bad = _call("PATCH", path, cookies=boss.cookies, json={"beta_status": "vip"}, headers=ORIGIN_OK)
    assert bad.status_code == 422

    other_admin = _person("deputy", admin=True)
    refused = _call(
        "PATCH",
        f"/admin/accounts/{other_admin.id}",
        cookies=boss.cookies,
        json={"beta_status": "blocked"},
        headers=ORIGIN_OK,
    )
    assert refused.status_code == 422 and "always allowed" in refused.json()["detail"]

    out = _call("POST", f"{path}/sign-out", cookies=boss.cookies, headers=ORIGIN_OK)
    assert out.status_code == 200 and out.json()["ended"] == 1
    assert _call("GET", "/me", cookies=tester.cookies).status_code == 401
    missing = _call(
        "POST", "/admin/accounts/999999999/sign-out", cookies=boss.cookies, headers=ORIGIN_OK
    )
    assert missing.status_code == 404


def test_the_kill_switch_from_a_signed_in_admin() -> None:
    boss = _person("switch", admin=True)
    r = _call(
        "POST", "/admin/kill-switch", cookies=boss.cookies, json={"paused": True}, headers=ORIGIN_OK
    )
    assert r.status_code == 200 and r.json() == {"paused": True} and capacity.is_paused()
    assert _call("GET", "/admin/kill-switch", cookies=boss.cookies).json() == {"paused": True}
    r = _call(
        "POST",
        "/admin/kill-switch",
        json={"paused": False},
        headers={"Authorization": f"Bearer {KEY}"},
    )
    assert r.json() == {"paused": False}
