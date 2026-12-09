"""Tenant isolation (Checkpoint 3.6, D-31): account B never reaches account A's jobs, approvals or
repos, through any route (first guard), and row-level security hides them even from a query
with no filter at all (second guard).

Real Postgres and an in-process DBOS; the API over ASGI with session cookies.
"""

import asyncio
import secrets
import time
from collections.abc import Iterator
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any

import httpx
import pytest
from dbos import DBOS, SetWorkflowID, WorkflowHandle
from sqlalchemy import func, select, text, update

from tests.fake_github import FakeGitHub, make_private_key
from warden.accounts import store
from warden.accounts.permissions import set_role_lookup
from warden.accounts.tenant import TENANT_ROLE, tenant_session
from warden.agent.loop import approval_topic
from warden.auth import sessions
from warden.config import get_settings
from warden.db import approvals as approvals_db
from warden.db import upgrade as upgrade_db
from warden.db.jobs import record_job_started, record_job_stats, record_job_status
from warden.db.models import (
    Approval,
    AuditLog,
    Installation,
    Job,
    Repo,
    UpgradeJob,
    WorkspaceFile,
)
from warden.db.sandbox import save_workspace_file
from warden.db.session import new_session
from warden.integrations.github_app import GitHubError
from warden.main import app
from warden.observability.audit import write_audit
from warden.upgrade import workflow as upgrade

ORIGIN = "https://warden.example"
KEY = "k" * 40


@DBOS.workflow()
def waits_for_a_decision(topic: str) -> object:
    """Stands in for a job blocked on an approval (the real loop is tested in test_upgrade_*)."""
    return DBOS.recv(topic, 60)


@dataclass
class Tenant:
    account_id: int
    login: str
    cookie: dict[str, str]
    installation: int
    repo_id: int
    repo: str
    job_id: str
    call_key: str


def _tenant(tag: str) -> Tenant:
    """One account with one installation, one repo and one upgrade job waiting for approval."""
    base = 10**9 + secrets.randbelow(10**9)
    login = f"{tag}{base}"
    account = store.upsert_account(github_id=base, login=login, avatar_url="", admin=False)
    store.upsert_installation(base, login, "User", suspended=False)
    store.link_account(account.id, [base])
    repo = f"{login}/app"
    store.add_repos(base, [{"id": base + 1, "full_name": repo, "private": False}])
    job_id = f"tenancy-{tag}-{base}"
    upgrade_db.save_upgrade_job(
        UpgradeJob(
            job_id=job_id,
            repo=repo,
            installation_id=base,
            repo_id=base + 1,
            pr_number=7,
            head_sha="a" * 40,
            head_ref="renovate/zod-4.x",
            base_branch="main",
            title="Update zod to v4",
            bump="major",
            packages="zod 3.25.76 -> 4.6.7",
        )
    )
    record_job_started(job_id, "upgrade")
    record_job_stats(job_id, {"steps": 9, "llm_requests": 9, "tokens": 72_000})
    write_audit(
        job_id=job_id, step=4, actor="agent", action="run_tests", args={}, result="ok: PASSED"
    )
    save_workspace_file(job_id, "src/errors.ts", "x = err.issues\n")
    key = f"{job_id}:8:0"
    approvals_db.open_approval(
        call_key=key,
        job_id=job_id,
        tool="open_pr",
        rule_id="approve-major-pr",
        reason="A person reviews every major-version upgrade.",
        request='{"branch": "warden/zod-v4"}',
        summary="open_pr warden/zod-v4: 1 file changed (src/errors.ts)",
        timeout_s=86_400,
    )
    record_job_status(job_id, "waiting_approval")
    cookie = {sessions.COOKIE: sessions.create(account.id, 1)}
    return Tenant(account.id, login, cookie, base, base + 1, repo, job_id, key)


@pytest.fixture
def tenants(dbos_runtime: None, monkeypatch: pytest.MonkeyPatch) -> Iterator[tuple[Tenant, Tenant]]:
    monkeypatch.setenv("DASHBOARD_ORIGIN", ORIGIN)
    monkeypatch.setenv("WARDEN_API_KEY", KEY)
    get_settings.cache_clear()
    set_role_lookup(owner_is_admin)
    yield _tenant("alice"), _tenant("bob")
    set_role_lookup(None)
    get_settings.cache_clear()


ROLES: dict[str, str] = {}  # login -> role on any repo, for tests that need someone else


def owner_is_admin(login: str, repo: str, _installation: int) -> str:
    """Stands in for GitHub: a personal repo's owner is admin, others what ROLES says (read)."""
    if repo.lower().startswith(f"{login.lower()}/"):
        return "admin"
    if login in ROLES and ROLES[login] == "github-down":
        raise GitHubError(502, "Bad Gateway")
    return ROLES.get(login, "read")


def _call(
    method: str, path: str, *, cookies: dict[str, str] | None = None, **kw: Any
) -> httpx.Response:
    async def go() -> httpx.Response:
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="https://api.test", cookies=cookies
        ) as c:
            return await c.request(method, path, **kw)

    return asyncio.run(go())


# Every account-scoped route that takes an ID: each must answer B with 404 for A's IDs.
FOREIGN = [
    ("GET", "/jobs/{job}"),
    ("GET", "/jobs/{job}/approvals"),
    ("GET", "/jobs/{job}/diff"),
    ("POST", "/jobs/{job}/approve"),
    ("POST", "/jobs/{job}/reject"),
    ("PATCH", "/repos/{repo}"),
    ("GET", "/repos/{repo}/policy"),
]


@pytest.mark.parametrize(("method", "path"), FOREIGN)
def test_another_accounts_ids_answer_404(
    tenants: tuple[Tenant, Tenant], method: str, path: str
) -> None:
    a, b = tenants
    url = path.format(job=a.job_id, repo=a.repo_id)
    body = {"enabled": False} if method == "PATCH" else {"note": "mine now"}
    r = _call(method, url, cookies=b.cookie, json=body, headers={"Origin": ORIGIN})
    assert r.status_code == 404, r.text
    unknown = path.format(job="no-such-job", repo=1)  # indistinguishable from a missing ID
    assert (
        _call(method, unknown, cookies=b.cookie, json=body, headers={"Origin": ORIGIN}).json()
        == (r.json())
        or method == "PATCH"
    )
    with new_session() as s:  # and nothing changed
        assert s.get_one(Approval, a.call_key).status == "pending"
        assert s.get_one(Repo, a.repo_id).enabled is False


def test_lists_show_only_the_accounts_own_jobs_and_approvals(
    tenants: tuple[Tenant, Tenant],
) -> None:
    a, b = tenants
    jobs = _call("GET", "/jobs", cookies=b.cookie, params={"limit": 200}).json()
    assert b.job_id in {j["job_id"] for j in jobs} and a.job_id not in {j["job_id"] for j in jobs}
    assert _call("GET", "/jobs", cookies=b.cookie, params={"repo": a.repo}).json() == []
    inbox = _call("GET", "/approvals", cookies=b.cookie).json()
    assert [x["call_key"] for x in inbox] == [b.call_key]
    repos = _call("GET", "/repos", cookies=b.cookie).json()["repos"]
    assert [r["id"] for r in repos] == [b.repo_id]

    admin = {"Authorization": f"Bearer {KEY}"}  # the bearer key (admin scripts) sees all
    every = {x["call_key"] for x in _call("GET", "/approvals", headers=admin).json()}
    assert {a.call_key, b.call_key} <= every
    assert _call("GET", f"/jobs/{a.job_id}", headers=admin).status_code == 200
    assert _call("GET", "/jobs", headers={"Authorization": "Bearer wrong"}).status_code == 401


def test_the_job_page_shows_steps_audit_approvals_and_totals(
    tenants: tuple[Tenant, Tenant],
) -> None:
    a, _ = tenants
    page = _call("GET", f"/jobs/{a.job_id}", cookies=a.cookie).json()
    assert (page["status"], page["repo"], page["pr_number"]) == ("waiting_approval", a.repo, 7)
    assert page["renovate_pr_url"] == f"https://github.com/{a.repo}/pull/7"
    assert page["delivered_pr_url"] is None
    assert [(x["action"], x["result"]) for x in page["audit"]] == [("run_tests", "ok: PASSED")]
    (approval,) = page["approvals"]
    assert approval["summary"] == "open_pr warden/zod-v4: 1 file changed (src/errors.ts)"
    assert approval["request"] == {"branch": "warden/zod-v4"}
    totals = page["totals"]
    assert totals["files_changed"] == ["src/errors.ts"]
    assert totals["last_test_result"] == "ok: PASSED"
    assert (totals["llm_requests"], totals["tokens"], totals["steps"]) == (9, 72_000, 9)
    assert totals["model"] == get_settings().gemini_model
    listed = _call("GET", "/jobs", cookies=a.cookie, params={"status": "waiting_approval"}).json()
    assert a.job_id in {j["job_id"] for j in listed}


def test_an_account_approves_its_own_job_and_the_job_wakes(tenants: tuple[Tenant, Tenant]) -> None:
    a, _ = tenants
    with SetWorkflowID(a.job_id):
        handle: WorkflowHandle[object] = DBOS.start_workflow(
            waits_for_a_decision, approval_topic(a.call_key)
        )
    no_origin = _call("POST", f"/jobs/{a.job_id}/approve", cookies=a.cookie, json={})
    assert no_origin.status_code == 403  # CSRF guard: the dashboard's Origin only
    r = _call(
        "POST",
        f"/jobs/{a.job_id}/approve",
        cookies=a.cookie,
        json={"by": "someone else", "note": "looks right"},
        headers={"Origin": ORIGIN},
    )
    assert r.status_code == 200, r.text
    assert (r.json()["status"], r.json()["decided_by"]) == ("approved", a.login)  # not the body's
    assert handle.get_result(polling_interval_sec=0.1) == {"status": "approved"}
    again = _call("POST", f"/jobs/{a.job_id}/reject", cookies=a.cookie, headers={"Origin": ORIGIN})
    assert again.status_code == 404 and again.json()["detail"] == "this job has no pending approval"


def test_an_expired_approval_can_no_longer_be_approved(tenants: tuple[Tenant, Tenant]) -> None:
    a, _ = tenants
    with new_session() as s, s.begin():
        s.execute(
            update(Approval)
            .where(Approval.call_key == a.call_key)
            .values(expires_at=datetime.now(UTC) - timedelta(seconds=1))
        )
    r = _call("POST", f"/jobs/{a.job_id}/approve", cookies=a.cookie, headers={"Origin": ORIGIN})
    assert r.status_code == 404


def _teammate(a: Tenant, login: str) -> dict[str, str]:
    mate = store.upsert_account(
        github_id=10**9 + secrets.randbelow(10**9), login=login, avatar_url="", admin=False
    )
    store.link_account(mate.id, [a.installation])  # what GET /user/installations said at sign-in
    return {sessions.COOKIE: sessions.create(mate.id, 1)}


def test_a_read_only_teammate_sees_the_job_but_cannot_decide(
    tenants: tuple[Tenant, Tenant],
) -> None:
    a, _ = tenants
    reader = _teammate(a, "reader")  # GitHub lists the installation for read access too
    page = _call("GET", f"/jobs/{a.job_id}", cookies=reader)
    assert page.status_code == 200 and page.json()["can_decide"] is False
    assert _call("GET", f"/jobs/{a.job_id}", cookies=a.cookie).json()["can_decide"] is True
    inbox = _call("GET", "/approvals", cookies=reader).json()
    assert [(x["call_key"], x["can_decide"]) for x in inbox] == [(a.call_key, False)]

    for verb in ("approve", "reject"):
        r = _call("POST", f"/jobs/{a.job_id}/{verb}", cookies=reader, headers={"Origin": ORIGIN})
        assert r.status_code == 403, r.text
        assert "You need write access" in r.json()["detail"] and "is: read" in r.json()["detail"]
    with new_session() as s:
        assert s.get_one(Approval, a.call_key).status == "pending"


def test_a_writer_teammate_may_decide_and_github_down_means_no(
    tenants: tuple[Tenant, Tenant], monkeypatch: pytest.MonkeyPatch
) -> None:
    a, _ = tenants
    monkeypatch.setitem(ROLES, "writer", "maintain")
    monkeypatch.setitem(ROLES, "unsure", "github-down")
    unsure = _teammate(a, "unsure")
    down = _call("POST", f"/jobs/{a.job_id}/reject", cookies=unsure, headers={"Origin": ORIGIN})
    assert down.status_code == 503  # fail closed: no answer from GitHub, no decision
    assert _call("GET", f"/jobs/{a.job_id}", cookies=unsure).json()["can_decide"] is False

    writer = _teammate(a, "writer")
    with SetWorkflowID(a.job_id):
        handle: WorkflowHandle[object] = DBOS.start_workflow(
            waits_for_a_decision, approval_topic(a.call_key)
        )
    r = _call("POST", f"/jobs/{a.job_id}/reject", cookies=writer, headers={"Origin": ORIGIN})
    assert r.status_code == 200 and r.json()["decided_by"] == "writer"
    assert handle.get_result(polling_interval_sec=0.1) == {"status": "rejected"}


def test_row_level_security_hides_other_tenants_even_without_a_filter(
    tenants: tuple[Tenant, Tenant],
) -> None:
    a, b = tenants
    unfiltered = {
        "jobs": select(Job.id),
        "upgrade_jobs": select(UpgradeJob.job_id),
        "approvals": select(Approval.job_id),
        "audit_log": select(AuditLog.job_id),
        "workspace_files": select(WorkspaceFile.job_id),
    }
    with tenant_session(b.account_id) as s:
        for table, stmt in unfiltered.items():
            seen = set(s.scalars(stmt))
            assert a.job_id not in seen and b.job_id in seen, table
        assert set(s.scalars(select(Repo.id))) == {b.repo_id}
        assert set(s.scalars(select(Installation.id))) == {b.installation}
        changed = s.execute(
            update(Approval)
            .where(Approval.call_key == a.call_key)
            .values(note="hijacked")
            .returning(Approval.call_key)
        ).all()
        assert changed == []  # writes are fenced too
    with new_session() as s, s.begin():  # no account set: fail closed, never all rows
        s.execute(text(f"SET LOCAL ROLE {TENANT_ROLE}"))
        assert s.scalar(select(func.count()).select_from(Job)) == 0
        assert s.scalar(select(func.count()).select_from(Approval)) == 0


def test_the_diff_preview_compares_the_jobs_files_with_the_renovate_head(
    tenants: tuple[Tenant, Tenant],
) -> None:
    a, _ = tenants
    gh = FakeGitHub(a.repo)
    gh.files["a" * 40] = {"src/errors.ts": "x = err.errors\n"}  # the Renovate PR's head commit
    save_workspace_file(a.job_id, "src/new.ts", "export {}\n")
    upgrade.set_collaborators(gh.app(make_private_key()), None)
    try:
        r = _call("GET", f"/jobs/{a.job_id}/diff", cookies=a.cookie)
    finally:
        upgrade.set_collaborators(None, None)
    assert r.status_code == 200, r.text
    files = {f["path"]: f for f in r.json()["files"]}
    assert files["src/errors.ts"]["status"] == "modified"
    assert "-x = err.errors" in files["src/errors.ts"]["diff"]
    assert "+x = err.issues" in files["src/errors.ts"]["diff"]
    assert files["src/new.ts"]["status"] == "added"
    assert r.json()["full_diff_url"] is None  # no fix PR yet


def test_sign_out_everywhere_and_delete_account(tenants: tuple[Tenant, Tenant]) -> None:
    a, b = tenants
    other_device = {sessions.COOKIE: sessions.create(a.account_id, 1)}
    out = _call("POST", "/auth/logout-everywhere", cookies=a.cookie, headers={"Origin": ORIGIN})
    assert out.status_code == 204
    assert _call("GET", "/me", cookies=a.cookie).status_code == 401
    assert _call("GET", "/me", cookies=other_device).status_code == 401

    # A's installation becomes an organization's that B is a member of: B's delete must keep it.
    store.upsert_installation(a.installation, "acme", "Organization", suspended=False)
    store.link_account(b.account_id, [b.installation, a.installation])

    assert _call("DELETE", "/me", cookies=b.cookie).status_code == 403  # Origin required
    gone = _call("DELETE", "/me", cookies=b.cookie, headers={"Origin": ORIGIN})
    assert gone.status_code == 204
    assert _call("GET", "/me", cookies=b.cookie).status_code == 401
    assert store.get_account(b.account_id) is None

    def erased() -> bool:  # B's own personal installation: the durable uninstall cleanup ran
        with new_session() as s:
            return s.get(UpgradeJob, b.job_id) is None and s.get(Repo, b.repo_id) is None

    deadline = time.monotonic() + 20
    while not erased() and time.monotonic() < deadline:
        time.sleep(0.2)
    assert erased()
    with new_session() as s:  # the organization's history stays
        assert s.get(UpgradeJob, a.job_id) is not None and s.get(Repo, a.repo_id) is not None
        assert s.get_one(Approval, a.call_key).status == "pending"


def test_the_effective_policy_is_the_committed_file_else_the_preset(
    tenants: tuple[Tenant, Tenant],
) -> None:
    a, _ = tenants
    gh = FakeGitHub(a.repo)
    upgrade.set_collaborators(gh.app(make_private_key()), None)
    try:
        preset = _call("GET", f"/repos/{a.repo_id}/policy", cookies=a.cookie).json()
        gh.files["main"] = {".warden/policy.yaml": "version: 1\n"}
        committed = _call("GET", f"/repos/{a.repo_id}/policy", cookies=a.cookie).json()
        gh.files["main"] = {".warden/policy.yaml": "deny: [oops\n"}
        broken = _call("GET", f"/repos/{a.repo_id}/policy", cookies=a.cookie).json()
    finally:
        upgrade.set_collaborators(None, None)
    assert (preset["source"], preset["preset"]) == ("preset", "standard")
    assert preset["text"].startswith("# Warden preset: standard")
    assert committed == {
        "source": "file",
        "path": ".warden/policy.yaml",
        "text": "version: 1\n",
        "rules": [],
        "budget": {},
        "error": None,
    }
    # the rules as the gate reads them, for the dashboard's policy card
    by_id = {r["id"]: r for r in preset["rules"]}
    assert by_id["no-push-main"]["decision"] == "deny"
    assert by_id["no-push-main"]["branches"] == ["main", "master"]
    assert by_id["approve-major-pr"]["decision"] == "ask"
    assert by_id["approve-major-pr"]["bump"] == ["major"]
    assert by_id["warden-branches"]["decision"] == "allow"
    assert broken["rules"] == [] and "policy.yaml" in broken["error"]


def test_a_cancelled_job_shows_as_cancelled_not_running(tenants: tuple[Tenant, Tenant]) -> None:
    a, _ = tenants
    with SetWorkflowID(a.job_id):
        DBOS.start_workflow(waits_for_a_decision, approval_topic(a.call_key))
    DBOS.cancel_workflow(a.job_id)  # from outside: Warden's "job finished" code never runs
    with new_session() as s:
        assert s.get_one(Job, a.job_id).status == "waiting_approval"  # the row alone is stale
    page = _call("GET", f"/jobs/{a.job_id}", cookies=a.cookie).json()
    assert page["status"] == "cancelled"
    listed = {j["job_id"]: j["status"] for j in _call("GET", "/jobs", cookies=a.cookie).json()}
    assert listed[a.job_id] == "cancelled"
