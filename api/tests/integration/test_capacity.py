"""Capacity and sign-ups (Checkpoint 3.8, D-32): per-person caps (organization members each have
their own), the global user-pool cap,
queueing instead of dropping, the kill switch, admins exempt, blocked and waitlisted accounts, the
repo cap, and open sign-ups with its switch.

Real Postgres; admission decided by `capacity.admit` with a controllable clock and a short "day".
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

from warden.accounts import admin, capacity, store
from warden.auth import sessions
from warden.config import get_settings
from warden.db import upgrade as upgrade_db
from warden.db.jobs import record_job_finished, record_job_started, record_job_status
from warden.db.models import UpgradeJob
from warden.db.session import new_session
from warden.llm.budget import QuotaCalendar
from warden.main import app

ORIGIN = "https://warden.example"
DAY_S = 3_600  # a short "day" so a reset can be simulated by moving the clock
LIVE: set[str] = set()


class Clock:
    def __init__(self) -> None:
        self.at = datetime.now(UTC)

    def __call__(self) -> datetime:
        return self.at

    def next_day(self) -> None:
        _, reset = capacity.day_bounds(self.at, get_settings())
        self.at = reset + timedelta(seconds=1)


@dataclass
class Owner:
    account_id: int
    login: str
    installation: int
    cookie: dict[str, str]


@pytest.fixture
def clock(dbos_runtime: None, monkeypatch: pytest.MonkeyPatch) -> Iterator[Clock]:
    monkeypatch.setenv("DASHBOARD_ORIGIN", ORIGIN)
    monkeypatch.setenv("REPO_ALLOWLIST", "")
    # The user pool is global: give tests room, except the one that tests the pool itself.
    monkeypatch.setenv(
        "GEMINI_DAILY_REQUESTS_USER_JOBS", str(get_settings().user_job_request_estimate * 10_000)
    )
    get_settings.cache_clear()
    monkeypatch.setattr(capacity, "_gemini_left", lambda: None)  # no Gemini ledger in tests
    c = Clock()
    capacity.set_clock(c, QuotaCalendar(day_seconds=DAY_S))
    LIVE.clear()  # queued test jobs are not real workflows: tests say which ones still wait
    monkeypatch.setattr(capacity, "_waiting_workflows", _still_waiting)
    capacity.set_paused(False, "test")
    yield c
    capacity.set_clock(None)
    capacity.set_paused(False, "test")
    get_settings.cache_clear()


def _still_waiting(job_ids: list[str]) -> set[str]:
    return {j for j in job_ids if j in LIVE}


def _owner(tag: str, *, admin: bool = False, status: str = "allowed") -> Owner:
    base = 10**9 + secrets.randbelow(10**9)
    login = f"{tag}{base}"
    account = store.upsert_account(github_id=base, login=login, avatar_url="", admin=admin)
    if not admin:
        store.set_beta_status(login, status)
    store.upsert_installation(base, login, "User", suspended=False)
    store.link_account(account.id, [base])
    store.add_repos(
        base,
        [{"id": base + n, "full_name": f"{login}/r{n}", "private": False} for n in range(1, 6)],
    )
    return Owner(account.id, login, base, {sessions.COOKIE: sessions.create(account.id, 1)})


def _job(owner: Owner, n: int = 1, repo: str = "") -> str:
    job_id = f"cap-{owner.installation}-{n}-{secrets.token_hex(3)}"
    upgrade_db.save_upgrade_job(
        UpgradeJob(
            job_id=job_id,
            repo=repo or f"{owner.login}/r1",
            installation_id=owner.installation,
            pr_number=n,
            head_sha="b" * 40,
            head_ref="renovate/x",
            base_branch="main",
            title="Update x",
            bump="major",
            packages="x 1.0.0 -> 2.0.0",
        )
    )
    return job_id


def _finish(job_id: str) -> None:
    record_job_started(job_id, "upgrade")
    record_job_finished(job_id, "succeeded")


def _start(job_id: str) -> None:  # admitted and still running
    record_job_started(job_id, "upgrade")
    record_job_status(job_id, "running")


def _call(method: str, path: str, *, cookies: dict[str, str], **kw: Any) -> httpx.Response:
    async def go() -> httpx.Response:
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="https://api.test", cookies=cookies
        ) as c:
            return await c.request(method, path, **kw)

    return asyncio.run(go())


def test_a_second_job_on_the_same_day_queues_and_starts_after_the_reset(clock: Clock) -> None:
    owner = _owner("daily")
    first = _job(owner, 1)
    assert capacity.admit(first).admitted
    _finish(first)
    second = _job(owner, 2)
    waiting = capacity.admit(second)
    assert not waiting.admitted and not waiting.give_up
    assert "Daily limit reached (1 job a day)" in waiting.reason
    _, reset = capacity.day_bounds(clock.at, get_settings())
    assert 0 < waiting.wait_s <= (reset - clock.at).total_seconds() + 5  # sleeps until the reset
    with new_session() as s:
        row = s.get_one(UpgradeJob, second)
        assert row.queued_until is not None and row.queue_reason == waiting.reason
    clock.next_day()
    started = capacity.admit(second)
    assert (started.admitted, started.purpose) == (True, "user")
    with new_session() as s:
        row = s.get_one(UpgradeJob, second)
        assert (row.pool, row.queued_until, row.queue_reason) == ("user_jobs", None, None)


def test_one_job_at_a_time_per_installation(clock: Clock) -> None:
    owner = _owner("running")
    first = _job(owner, 1)
    assert capacity.admit(first).admitted
    _start(first)
    clock.next_day()  # a new day: the daily cap is free, the running cap is not
    second = capacity.admit(_job(owner, 2))
    assert not second.admitted and "Another of your jobs is running" in second.reason
    assert second.wait_s == get_settings().admission_recheck_s


def test_the_global_user_pool_caps_all_users_together(
    clock: Clock, monkeypatch: pytest.MonkeyPatch
) -> None:
    with new_session() as s:  # user jobs already admitted today by other tests
        used = capacity.user_jobs_today(s, capacity.day_bounds(clock.at, get_settings())[0])
    monkeypatch.setenv(
        "GEMINI_DAILY_REQUESTS_USER_JOBS",
        str(get_settings().user_job_request_estimate * (used + 1)),
    )  # one slot left
    get_settings.cache_clear()
    assert capacity.user_slots(get_settings()) == used + 1
    alice, bob = _owner("alice"), _owner("bob")
    assert capacity.admit(_job(alice)).admitted
    blocked = capacity.admit(_job(bob))
    assert not blocked.admitted and "today's capacity" in blocked.reason

    monkeypatch.setenv(
        "GEMINI_DAILY_REQUESTS_USER_JOBS", str(get_settings().user_job_request_estimate * 10_000)
    )
    get_settings.cache_clear()
    # The ledger: the users' pool has room, but the day's 500 are nearly gone (an admin used them).
    monkeypatch.setattr(
        capacity, "_gemini_left", lambda: {"user_jobs": 300, "eval_dev": 0, "day": 10}
    )
    clock.next_day()
    assert "today's capacity" in capacity.admit(_job(bob, 3)).reason
    q = _call("GET", "/quota", cookies=bob.cookie).json()
    assert q["high_demand"] is True  # the dashboard shows the high-demand notice


def test_admins_skip_the_caps_and_use_the_eval_pool(clock: Clock) -> None:
    admin = _owner("boss", admin=True)
    for n in range(3):
        decision = capacity.admit(_job(admin, n))
        assert (decision.admitted, decision.purpose) == (True, "dev")
    capacity.set_paused(True, "test")
    assert capacity.admit(_job(admin, 9)).admitted  # the kill switch holds user jobs only


def test_the_kill_switch_holds_new_user_jobs(clock: Clock) -> None:
    owner = _owner("paused")
    capacity.set_paused(True, "test")
    held = capacity.admit(_job(owner))
    assert not held.admitted and "paused new user jobs" in held.reason and not held.give_up
    capacity.set_paused(False, "test")
    assert capacity.admit(_job(owner, 2)).admitted


def test_blocked_or_waitlisted_owners_run_nothing(clock: Clock) -> None:
    for status in ("blocked", "waitlist"):
        owner = _owner(status, status=status)
        decision = capacity.admit(_job(owner))
        assert decision.give_up and not decision.admitted
        assert not capacity.repo_may_run(owner.installation + 1, owner.installation)  # trigger
    ok = _owner("fine")
    assert capacity.repo_may_run(ok.installation + 1, ok.installation)


def test_organization_members_each_have_their_own_allowance(clock: Clock) -> None:
    """D-32 amended: a job is charged to whoever switched its repo on, so two members of one
    organization each get 1 job a day; a blocked member's repos stop, the other's keep going."""
    alice, bob = _owner("orgalice"), _owner("orgbob")
    org = 10**9 + secrets.randbelow(10**9)
    store.upsert_installation(org, f"org{org}", "Organization", suspended=False)
    for member in (alice, bob):
        store.link_account(member.account_id, [org])
    store.add_repos(
        org, [{"id": org + n, "full_name": f"org{org}/r{n}", "private": False} for n in (1, 2)]
    )
    store.update_repo(alice.account_id, org + 1, enabled=True, preset=None)
    store.update_repo(bob.account_id, org + 2, enabled=True, preset=None)
    in_org = Owner(alice.account_id, alice.login, org, alice.cookie)

    assert capacity.admit(_job(in_org, 1, f"org{org}/r1")).admitted  # alice's job
    assert capacity.admit(_job(in_org, 2, f"org{org}/r2")).admitted  # bob's: his own allowance
    again = capacity.admit(_job(in_org, 3, f"org{org}/r1"))
    assert not again.admitted and "Daily limit reached" in again.reason  # alice's second
    assert store.enabled_count(alice.account_id) == 1  # the repo cap counts per person too

    store.set_beta_status(bob.login, "blocked")
    assert not capacity.repo_may_run(org + 2, org)
    assert capacity.repo_may_run(org + 1, org)


def test_a_queued_job_is_never_dropped(clock: Clock) -> None:
    """D-32: however long the switch stays on, a queued job keeps waiting."""
    owner = _owner("patient")
    capacity.set_paused(True, "test")
    job = _job(owner)
    clock.at += timedelta(days=30)
    decision = capacity.admit(job)
    assert not decision.admitted and not decision.give_up and decision.wait_s > 0


def _queue(owner: Owner, n: int) -> str:
    """A job that queued (kill switch on) and whose workflow still waits."""
    capacity.set_paused(True, "test")
    job = _job(owner, n)
    assert not capacity.admit(job).admitted
    LIVE.add(job)
    clock_tick()
    return job


def clock_tick() -> None:  # created_at comes from the database clock: keep the order strict
    time.sleep(0.01)


def test_a_persons_oldest_queued_job_goes_first(clock: Clock) -> None:
    owner = _owner("fifo")
    older, newer = _queue(owner, 1), _queue(owner, 2)
    capacity.set_paused(False, "test")
    jumped = capacity.admit(newer)  # wakes first, but the older one is still waiting
    assert not jumped.admitted and "older job of yours" in jumped.reason
    assert capacity.admit(older).admitted
    LIVE.discard(older)
    assert "Daily limit reached" in capacity.admit(newer).reason  # tomorrow, then


def test_older_jobs_from_other_people_take_the_shared_slots_first(
    clock: Clock, monkeypatch: pytest.MonkeyPatch
) -> None:
    with new_session() as s:
        used = capacity.user_jobs_today(s, capacity.day_bounds(clock.at, get_settings())[0])
    monkeypatch.setenv(
        "GEMINI_DAILY_REQUESTS_USER_JOBS",
        str(get_settings().user_job_request_estimate * (used + 1)),
    )  # one slot left
    get_settings.cache_clear()
    alice, bob = _owner("firstalice"), _owner("secondbob")
    first, second = _queue(alice, 1), _queue(bob, 1)
    capacity.set_paused(False, "test")
    waiting = capacity.admit(second)
    assert not waiting.admitted and "2nd in line" in waiting.reason
    with new_session() as s:
        row = s.get_one(UpgradeJob, second)
        assert row.queue_reason == waiting.reason  # the job page shows its place in line
    assert capacity.admit(first).admitted
    LIVE.discard(first)
    assert "today's capacity" in capacity.admit(second).reason  # the last slot went to alice


def test_the_repo_cap_and_the_blocked_message(clock: Clock) -> None:
    owner = _owner("repos")
    ok = {"Origin": ORIGIN}
    base = owner.installation
    for n in (1, 2, 3):
        r = _call(
            "PATCH", f"/repos/{base + n}", cookies=owner.cookie, json={"enabled": True}, headers=ok
        )
        assert r.status_code == 200, r.text
    fourth = _call(
        "PATCH", f"/repos/{base + 4}", cookies=owner.cookie, json={"enabled": True}, headers=ok
    )
    assert fourth.status_code == 422 and "At most 3 repositories" in fourth.json()["detail"]
    assert (
        _call(
            "PATCH",
            f"/repos/{base + 1}",
            cookies=owner.cookie,
            json={"preset": "strict"},
            headers=ok,
        ).status_code
        == 200
    )

    admin = _owner("chief", admin=True)
    for n in (1, 2, 3, 4):
        r = _call(
            "PATCH",
            f"/repos/{admin.installation + n}",
            cookies=admin.cookie,
            json={"enabled": True},
            headers=ok,
        )
        assert r.status_code == 200  # admins are not capped

    store.set_beta_status(owner.login, "blocked")
    r = _call(
        "PATCH", f"/repos/{base + 5}", cookies=owner.cookie, json={"enabled": True}, headers=ok
    )
    assert r.status_code == 403 and "blocked" in r.json()["detail"]


def test_sign_ups_are_open_unless_switched_off(clock: Clock) -> None:
    def fresh(open_: bool) -> str:
        base = 10**9 + secrets.randbelow(10**9)
        return store.upsert_account(
            github_id=base, login=f"new{base}", avatar_url="", admin=False, signups_open=open_
        ).beta_status

    assert fresh(True) == "allowed"
    assert fresh(False) == "waitlist"
    owner = _owner("kept", status="blocked")  # an admin's block sticks across sign-ins
    again = store.upsert_account(
        github_id=owner.installation, login=owner.login, avatar_url="x", admin=False
    )
    assert again.beta_status == "blocked"


def test_quota_shows_today_against_the_caps(clock: Clock) -> None:
    owner = _owner("quota")
    first = _job(owner)
    assert capacity.admit(first).admitted
    _finish(first)
    q = _call("GET", "/quota", cookies=owner.cookie).json()
    assert (q["per_day"], q["running_max"], q["repos_max"], q["paused"]) == (1, 1, 3, False)
    assert q["high_demand"] is False
    assert (q["jobs_today"], q["running"], q["queued"], q["exempt"]) == (1, 0, 0, False)
    assert datetime.fromisoformat(q["resets_at"]) > clock.at


def test_admin_cli_blocks_signs_out_and_pauses(
    clock: Clock, capsys: pytest.CaptureFixture[str]
) -> None:
    owner = _owner("cli")
    assert admin.main(["block", owner.login]) == 0
    found = store.find_account(owner.login)
    assert found is not None and found.beta_status == "blocked"
    assert admin.main(["signout", owner.login]) == 0
    assert "ended 1 session(s)" in capsys.readouterr().out
    assert sessions.account_for(owner.cookie[sessions.COOKIE]) is None
    assert admin.main(["pause"]) == 0 and capacity.is_paused()
    assert admin.main(["resume"]) == 0 and not capacity.is_paused()
    assert admin.main(["allow", "nobody-signed-in-as-this"]) == 1
