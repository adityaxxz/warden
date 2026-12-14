"""Admission control for upgrade jobs on the shared free quota (D-32, Checkpoint 3.8).

Caps count per person (D-32 amended): a job is charged to the account that switched its repo on
(`repos.enabled_by`), so in an organization each member has their own allowance:

- an admin's jobs are exempt and draw on the eval/dev pool (D-38);
- otherwise: the kill switch, then 1 job running at a time, then 1 job a day, then the global
  daily cap on the user-jobs pool (pool size // the per-job request estimate) and the day's
  total Gemini requests (shown as "high demand");
- a repo whose owner is waitlisted or blocked runs nothing.

A job over a cap is queued, never dropped: the workflow sleeps durably and asks again (D-32). Every
decision runs under one advisory lock, so two jobs can never both take the last slot. The "day" is
the Gemini quota day, so caps and the pool reset together.
"""

from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

from dbos import DBOS
from sqlalchemy import func, select, text, update
from sqlalchemy.orm import Session

from warden.config import Settings, get_settings
from warden.db.models import Account, AccountInstallation, Job, Repo, RuntimeFlag, UpgradeJob
from warden.db.session import new_session
from warden.llm.budget import QuotaCalendar
from warden.llm.types import Purpose

PAUSE_FLAG = "user_jobs_paused"
LIVE_ROWS = ("running", "waiting_approval")
ENDED_IN_DBOS = frozenset({"CANCELLED", "ERROR", "MAX_RECOVERY_ATTEMPTS_EXCEEDED", "SUCCESS"})
_LOCK_KEY = 3_208_032  # pg_advisory_xact_lock: one admission decision at a time

_clock: Callable[[], datetime] = lambda: datetime.now(UTC)  # noqa: E731
_calendar = QuotaCalendar()


def set_clock(clock: Callable[[], datetime] | None, calendar: QuotaCalendar | None = None) -> None:
    """Tests: a fake 'now' and a short 'day' (None restores the real ones)."""
    global _clock, _calendar
    _clock = clock or (lambda: datetime.now(UTC))
    _calendar = calendar or QuotaCalendar()


def now() -> datetime:
    return _clock()


def day_bounds(at: datetime, settings: Settings) -> tuple[datetime, datetime]:
    tz = settings.gemini_reset_tz
    return _calendar.day_start(at, tz), _calendar.next_day(at, tz)


@dataclass(frozen=True)
class Admission:
    admitted: bool
    purpose: Purpose = "user"
    wait_s: int = 0
    reason: str = ""
    give_up: bool = False  # refused for good (no allowed account, or queued too long)

    def as_dict(self) -> dict[str, object]:
        return {
            "admitted": self.admitted,
            "purpose": self.purpose,
            "wait_s": self.wait_s,
            "reason": self.reason,
            "give_up": self.give_up,
        }


# --- flags ----------------------------------------------------------------------------------------


def is_paused(s: Session | None = None) -> bool:
    if s is None:
        with new_session() as fresh:
            return is_paused(fresh)
    flag = s.get(RuntimeFlag, PAUSE_FLAG)
    return flag is not None and flag.value == "true"


def set_paused(paused: bool, by: str) -> None:
    """The kill switch: stops new user jobs from starting; running ones finish."""
    with new_session() as s, s.begin():
        flag = s.get(RuntimeFlag, PAUSE_FLAG)
        if flag is None:
            s.add(RuntimeFlag(name=PAUSE_FLAG, value=str(paused).lower(), updated_by=by[:100]))
        else:
            flag.value, flag.updated_by = str(paused).lower(), by[:100]


# --- who ---------------------------------------------------------------------------------------


@dataclass(frozen=True)
class Owner:
    account_id: int
    admin: bool
    allowed: bool


def owner_of_repo(s: Session, repo: Repo | None, installation_id: int) -> Owner | None:
    """Who carries a repo's jobs: whoever switched it on; for a repo with no recorded enabler
    (its account deleted), the installation's admin, else its first allowed account."""
    if repo is not None and repo.enabled_by is not None:
        row = s.execute(
            select(Account.id, Account.role, Account.beta_status).where(
                Account.id == repo.enabled_by
            )
        ).first()
        if row is not None:
            return Owner(row[0], row[1] == "admin", row[1] == "admin" or row[2] == "allowed")
    fallback = s.execute(
        select(Account.id, Account.role)
        .join(AccountInstallation, AccountInstallation.account_id == Account.id)
        .where(
            AccountInstallation.installation_id == installation_id,
            (Account.role == "admin") | (Account.beta_status == "allowed"),
        )
        .order_by((Account.role == "admin").desc(), Account.id)
        .limit(1)
    ).first()
    return None if fallback is None else Owner(fallback[0], fallback[1] == "admin", True)


def _repo(s: Session, job: UpgradeJob) -> Repo | None:
    """The job's repos row, in the job's own installation."""
    if job.repo_id is not None:
        row = s.get(Repo, job.repo_id)
        if row is not None and row.installation_id == job.installation_id:
            return row
    return s.scalars(
        select(Repo)
        .where(Repo.full_name.ilike(job.repo), Repo.installation_id == job.installation_id)
        .limit(1)
    ).first()


def admin_repo(repo_id: int | None, installation_id: int) -> bool:
    """Whether a repo's jobs are carried by an admin (D-46: only those may run the plain arm)."""
    with new_session() as s:
        repo = s.get(Repo, repo_id) if repo_id is not None else None
        owner = owner_of_repo(s, repo, installation_id)
        return owner is not None and owner.admin


def repo_may_run(repo_id: int, installation_id: int) -> bool:
    """The webhook trigger's check: the repo's owner is allowed (not waitlisted or blocked)."""
    with new_session() as s:
        owner = owner_of_repo(s, s.get(Repo, repo_id), installation_id)
        return owner is not None and owner.allowed


def is_admin(s: Session, account_id: int) -> bool:
    return s.scalar(select(Account.role).where(Account.id == account_id)) == "admin"


# --- counts -------------------------------------------------------------------------------------


def _still_running(job_ids: list[str]) -> int:
    """Rows say running until Warden's finish code runs; a cancelled or dead workflow never gets
    there, so DBOS decides which of them really still run."""
    if not job_ids:
        return 0
    ended = {
        wf.workflow_id
        for wf in DBOS.list_workflows(workflow_ids=job_ids, load_input=False, load_output=False)
        if wf.status in ENDED_IN_DBOS
    }
    return len([j for j in job_ids if j not in ended])


def running_jobs(s: Session, account_id: int, except_job: str = "") -> int:
    ids = list(
        s.scalars(
            select(UpgradeJob.job_id)
            .join(Job, Job.id == UpgradeJob.job_id)
            .where(
                UpgradeJob.account_id == account_id,
                UpgradeJob.admitted_at.is_not(None),
                UpgradeJob.job_id != except_job,
                Job.status.in_(LIVE_ROWS),
            )
        )
    )
    return _still_running(ids)


def jobs_today(s: Session, account_id: int, since: datetime, except_job: str = "") -> int:
    return int(
        s.scalar(
            select(func.count())
            .select_from(UpgradeJob)
            .where(
                UpgradeJob.account_id == account_id,
                UpgradeJob.admitted_at >= since,
                UpgradeJob.job_id != except_job,
            )
        )
        or 0
    )


def user_jobs_today(s: Session, since: datetime) -> int:
    return int(
        s.scalar(
            select(func.count())
            .select_from(UpgradeJob)
            .where(UpgradeJob.pool == "user_jobs", UpgradeJob.admitted_at >= since)
        )
        or 0
    )


def user_slots(settings: Settings) -> int:
    """Jobs the user-jobs pool can carry in a day (D-32): 100 // 45 = 2 today."""
    return settings.gemini_daily_requests_user_jobs // max(1, settings.user_job_request_estimate)


def _gemini_left() -> dict[str, int] | None:
    """Gemini requests left today: per pool and in total (the 500 a day). None when Gemini is not
    configured (tests, local dev with a fake model). After the evals, the developer can set the
    user pool to 350 and the eval/dev pool to 500: users stop at 350, admins use what is left."""
    from warden.llm.runtime import get_router

    try:
        g = get_router().ledger.report()["gemini"]
        day = g["day"]["requests"]
        return {
            "user_jobs": int(g["pools"]["user_jobs"]["requests"]["remaining"]),
            "eval_dev": int(g["pools"]["eval_dev"]["requests"]["remaining"]),
            "day": max(0, int(day["limit"]) - int(day["used"])),
        }
    except (KeyError, TypeError, ValueError):
        return None


def high_demand(s: Session, settings: Settings, start: datetime, *, admin: bool) -> bool:
    """True when a new job of this kind would have to wait for the reset for lack of quota."""
    est = settings.user_job_request_estimate
    left = _gemini_left()
    if admin:
        return left is not None and min(left["eval_dev"], left["day"]) < est
    if user_jobs_today(s, start) >= user_slots(settings):
        return True
    return left is not None and min(left["user_jobs"], left["day"]) < est


# --- the decision -------------------------------------------------------------------------------


def _mark(s: Session, job_id: str, values: dict[str, object]) -> None:
    s.execute(update(UpgradeJob).where(UpgradeJob.job_id == job_id).values(**values))


def _ordinal(n: int) -> str:
    suffix = "th" if 10 <= n % 100 <= 20 else {1: "st", 2: "nd", 3: "rd"}.get(n % 10, "th")
    return f"{n}{suffix}"


def _waiting_workflows(job_ids: list[str]) -> set[str]:
    """Which of these jobs' workflows still wait (PENDING or ENQUEUED in DBOS)."""
    return {
        wf.workflow_id
        for wf in DBOS.list_workflows(workflow_ids=job_ids, load_input=False, load_output=False)
        if wf.status in ("PENDING", "ENQUEUED")
    }


def _older_waiting(s: Session, job: UpgradeJob, me: int, start: datetime) -> set[int]:
    """People with a queued job older than this one that could start now: their own oldest job
    goes first, and others' take the shared slots in order of arrival (D-32, first come first
    served). Someone who already ran today or has a job running cannot start now, so they do not
    hold up others; a cancelled or crashed workflow holds up no one."""
    rows = s.execute(
        select(UpgradeJob.job_id, UpgradeJob.account_id).where(
            UpgradeJob.admitted_at.is_(None),
            UpgradeJob.queued_until.is_not(None),
            UpgradeJob.account_id.is_not(None),
            (UpgradeJob.created_at < job.created_at)
            | ((UpgradeJob.created_at == job.created_at) & (UpgradeJob.job_id < job.job_id)),
        )
    ).all()
    if not rows:
        return set()
    live = _waiting_workflows([r[0] for r in rows])
    people = {acc for jid, acc in rows if jid in live and acc is not None}
    mine = {me} & people
    settings = get_settings()
    free = {
        p
        for p in people - mine
        if running_jobs(s, p) < settings.user_jobs_running
        and jobs_today(s, p, start) < settings.user_jobs_per_day
    }
    return mine | free


def stop_queued(job_id: str, reason: str) -> None:
    """A queued job ends without running (its PR moved on or closed while it waited)."""
    with new_session() as s, s.begin():
        _mark(s, job_id, {"queued_until": None, "queue_reason": reason})


def admit(job_id: str) -> Admission:
    """Decide whether the job may start now. Writes the outcome on its upgrade_jobs row."""
    settings = get_settings()
    at = now()
    start, reset = day_bounds(at, settings)
    until_reset = max(5, int((reset - at).total_seconds()) + 2)
    with new_session() as s, s.begin():
        s.execute(text("SELECT pg_advisory_xact_lock(:k)"), {"k": _LOCK_KEY})
        job = s.get_one(UpgradeJob, job_id)
        if job.admitted_at is not None:  # a re-run step after a crash: already decided
            return Admission(True, "dev" if job.pool == "eval_dev" else "user")
        owner = owner_of_repo(s, _repo(s, job), job.installation_id)

        charged = owner.account_id if owner is not None else None

        def wait(seconds: int, reason: str) -> Admission:
            """Queued, never dropped (D-32): sleep, then ask again."""
            until = at + timedelta(seconds=seconds)
            _mark(s, job_id, {"queued_until": until, "queue_reason": reason, "account_id": charged})
            return Admission(False, wait_s=seconds, reason=reason)

        # Admins, and the development allowlist (REPO_ALLOWLIST), skip the caps.
        if (owner is not None and owner.admin) or job.repo.lower() in settings.allowed_repos:
            _mark(
                s,
                job_id,
                {
                    "admitted_at": at,
                    "pool": "eval_dev",
                    "account_id": charged,
                    "queued_until": None,
                    "queue_reason": None,
                },
            )
            return Admission(True, "dev")
        if owner is None or not owner.allowed:
            reason = "The person who switched this repository on is waitlisted or blocked."
            _mark(s, job_id, {"queue_reason": reason, "account_id": charged})
            return Admission(False, reason=reason, give_up=True)
        me = owner.account_id
        if is_paused(s):
            return wait(settings.admission_recheck_s, "Warden has paused new user jobs for now.")
        if running_jobs(s, me, job_id) >= settings.user_jobs_running:
            return wait(
                settings.admission_recheck_s,
                "Another of your jobs is running; this one starts when it finishes.",
            )
        if jobs_today(s, me, start, job_id) >= settings.user_jobs_per_day:
            return wait(
                until_reset,
                f"Daily limit reached ({settings.user_jobs_per_day} job a day); "
                "starts after the reset.",
            )
        ahead = _older_waiting(s, job, me, start)
        if me in ahead:  # first come, first served within a person's own jobs
            return wait(
                settings.admission_recheck_s,
                "An older job of yours is waiting too; it goes first.",
            )
        if high_demand(s, settings, start, admin=False):
            return wait(
                until_reset,
                "Today's shared free quota for user jobs is used up; starts after the reset.",
            )
        # ... and across people: older waiting jobs that could start now take the slots first.
        room = user_slots(settings) - user_jobs_today(s, start)
        if len(ahead) >= room:
            return wait(
                settings.admission_recheck_s,
                f"In line for today's shared quota: {_ordinal(len(ahead) + 1)} in line.",
            )
        _mark(
            s,
            job_id,
            {
                "admitted_at": at,
                "pool": "user_jobs",
                "account_id": me,
                "queued_until": None,
                "queue_reason": None,
            },
        )
        return Admission(True, "user")


# --- what the dashboard shows -------------------------------------------------------------------


def quota_for(account_id: int) -> dict[str, object]:
    """`GET /quota`: this person's jobs today against the caps, and the shared state."""
    settings = get_settings()
    at = now()
    start, reset = day_bounds(at, settings)
    with new_session() as s:
        admin = is_admin(s, account_id)
        queued = int(
            s.scalar(
                select(func.count())
                .select_from(UpgradeJob)
                .join(Job, Job.id == UpgradeJob.job_id)
                .join(Repo, Repo.id == UpgradeJob.repo_id)
                .where(Repo.enabled_by == account_id, Job.status == "queued")
            )
            or 0
        )
        mine = {
            "jobs_today": jobs_today(s, account_id, start),
            "running": running_jobs(s, account_id),
            "queued": queued,
        }
        used = user_jobs_today(s, start)
        paused = is_paused(s)
        busy = high_demand(s, settings, start, admin=admin)
    return {
        # Shown to everyone as a "high demand" notice: today's free quota is used up for this
        # viewer's kind of job, so new jobs wait for the reset.
        "high_demand": busy,
        "exempt": admin,
        "per_day": settings.user_jobs_per_day,
        "running_max": settings.user_jobs_running,
        "repos_max": settings.user_repos_max,
        "resets_at": reset.isoformat(),
        "paused": paused,
        "user_pool": {"jobs_today": used, "jobs_max": user_slots(settings)},
        **mine,
    }
