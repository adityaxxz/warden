"""Admin Users screen routes (Checkpoint 3.9): admins and the bearer key only, 404 for everyone
else; the account list with activity; allow, waitlist and block; sign out everywhere; the kill
switch from a signed-in session (with the CSRF Origin check)."""

import asyncio
import secrets
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path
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


def _admin_routes() -> list[tuple[str, str]]:
    """Every admin route, read from the routers themselves: a new admin route is covered here
    without anyone remembering to add it."""
    from fastapi.routing import APIRoute

    from warden.accounts.admin_routes import router as admin_router
    from warden.evals.routes import router as eval_router

    return sorted(
        (method, route.path)
        for router in (admin_router, eval_router)
        for route in router.routes
        if isinstance(route, APIRoute)
        for method in route.methods or ()
    )


ADMIN_ROUTES = _admin_routes()


def test_every_admin_route_is_collected() -> None:
    paths = {p for _, p in ADMIN_ROUTES}
    assert {"/admin/accounts", "/admin/kill-switch", "/admin/overview"} <= paths
    assert {"/admin/evals/batches", "/admin/evals/batches/{batch}/retry"} <= paths
    assert all(p.startswith("/admin/") for p in paths)


@pytest.mark.parametrize(("method", "path"), ADMIN_ROUTES)
def test_admin_routes_are_404_for_everyone_but_admins(method: str, path: str) -> None:
    user = _person("plain")
    target = _person("target")
    url = path.replace("{account_id}", str(target.id)).replace("{batch}", "nope")
    body: dict[str, Any] | None = {} if method in ("POST", "PATCH", "PUT") else None
    signed_in = _call(method, url, cookies=user.cookies, json=body, headers=ORIGIN_OK)
    anonymous = _call(method, url, json=body)
    wrong_key = _call(method, url, json=body, headers={"Authorization": "Bearer nope"})
    assert (signed_in.status_code, anonymous.status_code, wrong_key.status_code) == (404, 404, 404)
    assert not capacity.is_paused()
    found = store.find_account(target.login)
    assert found is not None and found.beta_status == "allowed"


def test_the_overview_shows_quota_sandbox_evals_and_jobs() -> None:
    admin = _person("boss", admin=True)
    r = _call("GET", "/admin/overview", cookies=admin.cookies)
    assert r.status_code == 200, r.text
    data = r.json()
    assert {"quota", "sandbox", "evals", "jobs", "eval_pool_per_day"} <= data.keys()
    assert data["sandbox"]["credit_remaining_usd"] <= data["sandbox"]["credit_usd"]
    assert all({"done", "queued", "days_left"} <= b.keys() for b in data["evals"])


def test_retrying_errored_episodes_shows_the_estimate_before_anything_runs() -> None:
    from sqlalchemy import update

    from warden.db.models import EvalEpisode
    from warden.db.session import new_session
    from warden.evals import store as eval_store
    from warden.evals.episode import EpisodeSpec
    from warden.evals.routes import episode_id
    from warden.evals.scenario import load_scenarios

    batch = f"t{secrets.token_hex(4)}"
    root = Path(__file__).resolve().parents[3] / "evals" / "scenarios"
    sc = load_scenarios(root, "dev")[0]
    spec = EpisodeSpec(
        episode_id=episode_id(batch, sc.id, "pinned", 1),
        batch=batch,
        condition="pinned",
        repeat=1,
        provider="fake",
        scenario=sc,
    )
    assert eval_store.add_queued(spec.model_dump(mode="json"))
    with new_session() as s, s.begin():
        s.execute(update(EvalEpisode).where(EvalEpisode.batch == batch).values(status="error"))

    admin = _person("boss", admin=True)
    ok = {"cookies": admin.cookies, "headers": ORIGIN_OK}
    est = _call(
        "POST", f"/admin/evals/batches/{batch}/retry", json={"new_batch": f"{batch}-b"}, **ok
    )
    assert est.status_code == 200, est.text
    assert est.json()["confirm_needed"] is True
    assert est.json()["episodes"] == 1 and est.json()["queued"] == 0
    assert est.json()["estimated_requests"] == 40  # no finished episode yet: the default guess
    assert eval_store.batch_episodes(f"{batch}-b") == []  # nothing queued without a yes
    same = _call("POST", f"/admin/evals/batches/{batch}/retry", json={"new_batch": batch}, **ok)
    assert same.status_code == 422
    none = _call("POST", "/admin/evals/batches/nope/retry", json={"new_batch": "x"}, **ok)
    assert none.status_code == 404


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


READ_ONLY = {
    ("GET", "/admin/evals/batches"),
    ("GET", "/admin/evals/batches/{batch}"),
    ("GET", "/admin/evals/evidence"),
}


def test_the_eval_read_key_opens_only_the_eval_read_routes(monkeypatch: pytest.MonkeyPatch) -> None:
    read_key = "eval-read-" + secrets.token_hex(16)
    monkeypatch.setenv("WARDEN_EVAL_READ_KEY", read_key)
    get_settings.cache_clear()
    target = _person("target")
    auth = {"Authorization": f"Bearer {read_key}"}
    assert set(ADMIN_ROUTES) >= READ_ONLY
    for method, path in ADMIN_ROUTES:
        url = path.replace("{account_id}", str(target.id)).replace("{batch}", "nope")
        body: dict[str, Any] | None = {} if method in ("POST", "PATCH", "PUT") else None
        r = _call(method, url, json=body, headers=auth)
        if (method, path) in READ_ONLY:
            # the read routes answer (an unknown batch is a real 404 with its own message)
            assert r.status_code == 200 or r.json()["detail"] == "no such batch", (path, r.text)
        else:
            assert r.status_code == 404 and r.json()["detail"] == "Not Found", (method, path)
    assert not capacity.is_paused()
