"""Accounts, installations and repos (D-11, D-33, Checkpoint 3.5): every read and write here.

Account-scoped reads take the account and return only what it may see; anything else looks like
it does not exist (the routes answer 404, never 403, for another account's IDs).
"""

from collections.abc import Iterable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy import delete, func, select, update
from sqlalchemy.dialects.postgresql import insert

from warden.accounts.tenant import tenant_session
from warden.db.models import (
    Account,
    AccountInstallation,
    Installation,
    Repo,
    UpgradeJob,
    UserSession,
)
from warden.db.session import new_session

ROLES = ("user", "admin")
PRESETS = ("standard", "strict")


@dataclass(frozen=True)
class RepoView:
    id: int
    full_name: str
    private: bool
    enabled: bool
    preset: str
    installation_id: int
    suspended: bool

    def as_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "full_name": self.full_name,
            "private": self.private,
            "enabled": self.enabled,
            "preset": self.preset,
            "installation_id": self.installation_id,
            "suspended": self.suspended,
        }


def _now() -> datetime:
    return datetime.now(UTC)


def upsert_account(
    *, github_id: int, login: str, avatar_url: str, admin: bool, signups_open: bool = True
) -> Account:
    """Create or refresh an account at sign-in (D-32). A new account starts `allowed` while
    sign-ups are open, else on the `waitlist`; an existing one keeps its status (an admin's block
    or allow sticks). Admins (ADMIN_GITHUB_IDS) are always allowed."""
    values: dict[str, Any] = {"github_id": github_id, "login": login, "avatar_url": avatar_url}
    refresh = dict(values)
    if admin:
        refresh |= {"role": "admin", "beta_status": "allowed"}
    first = "allowed" if admin or signups_open else "waitlist"
    stmt = insert(Account).values(
        **values, **({"role": "admin"} if admin else {}), beta_status=first
    )
    stmt = stmt.on_conflict_do_update(
        index_elements=[Account.github_id], set_={**refresh, "updated_at": _now()}
    ).returning(Account)
    with new_session() as s, s.begin():
        row = s.execute(stmt).scalar_one()
        s.expunge(row)
        return row


def find_account(login: str) -> Account | None:
    """Admin tools: an account by GitHub login (case-insensitive)."""
    with new_session() as s:
        row = s.scalars(select(Account).where(Account.login.ilike(login))).first()
        if row is not None:
            s.expunge(row)
        return row


def get_account(account_id: int) -> Account | None:
    with new_session() as s:
        return s.get(Account, account_id)


def upsert_installation(installation_id: int, login: str, kind: str, suspended: bool) -> None:
    values = {
        "id": installation_id,
        "account_login": login,
        "account_type": kind,
        "suspended": suspended,
    }
    stmt = insert(Installation).values(**values)
    stmt = stmt.on_conflict_do_update(
        index_elements=[Installation.id], set_={**values, "updated_at": _now()}
    )
    with new_session() as s, s.begin():
        s.execute(stmt)


def set_suspended(installation_id: int, suspended: bool) -> None:
    with new_session() as s, s.begin():
        s.execute(
            update(Installation)
            .where(Installation.id == installation_id)
            .values(suspended=suspended, updated_at=_now())
        )


def link_account(account_id: int, installation_ids: Iterable[int]) -> None:
    """The account sees exactly these installations (GitHub's answer at this sign-in)."""
    ids = sorted(set(installation_ids))
    with new_session() as s, s.begin():
        s.execute(delete(AccountInstallation).where(AccountInstallation.account_id == account_id))
        for iid in ids:
            s.execute(
                insert(AccountInstallation)
                .values(account_id=account_id, installation_id=iid)
                .on_conflict_do_nothing()
            )


def installation_count(account_id: int) -> int:
    with new_session() as s:
        rows = s.execute(
            select(AccountInstallation.installation_id).where(
                AccountInstallation.account_id == account_id
            )
        ).all()
        return len(rows)


def add_repos(
    installation_id: int, repos: Iterable[dict[str, Any]], enable: frozenset[str] = frozenset()
) -> None:
    """Insert or refresh repos of an installation. A new repo starts disabled unless its name is
    in `enable` (the dev allowlist, so the demo repos stay on through the switch to sign-in)."""
    with new_session() as s, s.begin():
        for r in repos:
            name = str(r["full_name"])
            private = bool(r.get("private", False))
            stmt = insert(Repo).values(
                id=int(r["id"]),
                installation_id=installation_id,
                full_name=name,
                private=private,
                enabled=name.lower() in enable and not private,
            )
            s.execute(
                stmt.on_conflict_do_update(
                    index_elements=[Repo.id],
                    set_={
                        "installation_id": installation_id,
                        "full_name": name,
                        "private": private,
                        "updated_at": _now(),
                    },
                )
            )


def remove_repos(installation_id: int, repo_ids: Iterable[int]) -> None:
    ids = list(repo_ids)
    if not ids:
        return
    with new_session() as s, s.begin():
        s.execute(delete(Repo).where(Repo.installation_id == installation_id, Repo.id.in_(ids)))


def sync_repos(
    installation_id: int, repos: list[dict[str, Any]], enable: frozenset[str] = frozenset()
) -> None:
    """Make the installation's repos exactly `repos` (settings of the ones kept stay)."""
    add_repos(installation_id, repos, enable)
    keep = {int(r["id"]) for r in repos}
    with new_session() as s:
        have = s.scalars(select(Repo.id).where(Repo.installation_id == installation_id)).all()
    remove_repos(installation_id, [rid for rid in have if rid not in keep])


def installation_repo_names(installation_id: int) -> list[str]:
    with new_session() as s:
        return list(
            s.scalars(select(Repo.full_name).where(Repo.installation_id == installation_id)).all()
        )


def delete_installation(installation_id: int) -> None:
    """Repos and account links go with it (ON DELETE CASCADE)."""
    with new_session() as s, s.begin():
        s.execute(delete(Installation).where(Installation.id == installation_id))


def _visible(account_id: int):  # noqa: ANN202  (a SQLAlchemy select)
    return (
        select(Repo, Installation.suspended)
        .join(Installation, Installation.id == Repo.installation_id)
        .join(AccountInstallation, AccountInstallation.installation_id == Repo.installation_id)
        .where(AccountInstallation.account_id == account_id)
    )


def _view(repo: Repo, suspended: bool) -> RepoView:
    return RepoView(
        repo.id,
        repo.full_name,
        repo.private,
        repo.enabled,
        repo.preset,
        repo.installation_id,
        suspended,
    )


# The account's own views run as the tenant (D-31): the join filters, row-level security backs it.


def account_repos(account_id: int) -> list[RepoView]:
    with tenant_session(account_id) as s:
        rows = s.execute(_visible(account_id).order_by(Repo.full_name)).all()
        return [_view(r, bool(susp)) for r, susp in rows]


def account_repo(account_id: int, repo_id: int) -> RepoView | None:
    with tenant_session(account_id) as s:
        row = s.execute(_visible(account_id).where(Repo.id == repo_id)).first()
        return _view(row[0], bool(row[1])) if row else None


def update_repo(account_id: int, repo_id: int, *, enabled: bool | None, preset: str | None) -> None:
    values: dict[str, Any] = {"updated_at": _now()}
    if enabled is not None:
        values["enabled"] = enabled
        if enabled:  # D-32: the person who switches it on carries its jobs
            values["enabled_by"] = account_id
    if preset is not None:
        values["preset"] = preset
    mine = select(AccountInstallation.installation_id).where(
        AccountInstallation.account_id == account_id
    )
    with tenant_session(account_id) as s:
        s.execute(
            update(Repo).where(Repo.id == repo_id, Repo.installation_id.in_(mine)).values(**values)
        )


def enabled_count(account_id: int) -> int:
    """Repos this person switched on, anywhere (D-32: at most USER_REPOS_MAX unless an admin)."""
    with new_session() as s:
        return int(
            s.scalar(
                select(func.count())
                .select_from(Repo)
                .where(Repo.enabled_by == account_id, Repo.enabled.is_(True))
            )
            or 0
        )


def enabled_repo(full_name: str) -> RepoView | None:
    """The repo if jobs may start for it: enabled, public, and its installation not suspended."""
    with new_session() as s:
        row = s.execute(
            select(Repo, Installation.suspended)
            .join(Installation, Installation.id == Repo.installation_id)
            .where(Repo.full_name.ilike(full_name), Repo.enabled.is_(True))
        ).first()
    if row is None or row[1] or row[0].private:
        return None
    return _view(row[0], False)


def repo_id(full_name: str) -> int | None:
    """The repos row's ID for owner/name (any state), for linking a new job to it."""
    with new_session() as s:
        return s.scalar(select(Repo.id).where(Repo.full_name.ilike(full_name)).limit(1))


@dataclass(frozen=True)
class AccountRow:
    """One line of the admin Users screen (3.9). Only what Warden stores; no GitHub tokens."""

    id: int
    github_id: int
    login: str
    avatar_url: str
    role: str
    beta_status: str
    joined_at: datetime
    last_seen_at: datetime | None
    active_sessions: int
    installations: int
    enabled_repos: int
    jobs_today: int
    jobs_total: int
    signed_in_now: bool  # a session used in the last 15 minutes
    active_this_week: bool

    def as_dict(self) -> dict[str, Any]:
        return {
            **{k: getattr(self, k) for k in self.__dataclass_fields__},
            "joined_at": self.joined_at.isoformat(),
            "last_seen_at": self.last_seen_at.isoformat() if self.last_seen_at else None,
        }


def _within(seen: datetime | None, now: datetime, span: timedelta) -> bool:
    """An account with no sessions has no last-seen time (the subquery gives NULL)."""
    return seen is not None and now - seen <= span


def admin_accounts(day_start: datetime) -> list[AccountRow]:
    """Every account that has signed in, newest first, with its activity (system role: admins
    see across tenants)."""
    now = _now()
    live = UserSession.account_id == Account.id
    q = select(
        Account,
        select(func.max(UserSession.last_seen_at)).where(live).scalar_subquery(),
        select(func.count())
        .select_from(UserSession)
        .where(live, UserSession.expires_at > now)
        .scalar_subquery(),
        select(func.count())
        .select_from(AccountInstallation)
        .where(AccountInstallation.account_id == Account.id)
        .scalar_subquery(),
        select(func.count())
        .select_from(Repo)
        .where(Repo.enabled_by == Account.id, Repo.enabled.is_(True))
        .scalar_subquery(),
        select(func.count())
        .select_from(UpgradeJob)
        .where(UpgradeJob.account_id == Account.id, UpgradeJob.admitted_at >= day_start)
        .scalar_subquery(),
        select(func.count())
        .select_from(UpgradeJob)
        .where(UpgradeJob.account_id == Account.id)
        .scalar_subquery(),
    ).order_by(Account.created_at.desc(), Account.id.desc())
    with new_session() as s:
        return [
            AccountRow(
                a.id,
                a.github_id,
                a.login,
                a.avatar_url,
                a.role,
                a.beta_status,
                a.created_at,
                seen,
                int(active or 0),
                int(inst or 0),
                int(repos or 0),
                int(today or 0),
                int(total or 0),
                _within(seen, now, timedelta(minutes=15)),
                _within(seen, now, timedelta(days=7)),
            )
            for a, seen, active, inst, repos, today, total in s.execute(q).all()
        ]


def set_status_by_id(account_id: int, status: str) -> Account | None:
    """Admin: allow, waitlist or block one account (3.9). Admins always stay allowed."""
    with new_session() as s, s.begin():
        row = s.execute(
            update(Account)
            .where(Account.id == account_id, Account.role != "admin")
            .values(beta_status=status, updated_at=_now())
            .returning(Account)
        ).scalar_one_or_none()
        if row is not None:
            s.expunge(row)
        return row


def set_beta_status(login: str, status: str) -> Account | None:
    """Admin: allow, waitlist or block an account by GitHub login (D-32)."""
    with new_session() as s, s.begin():
        row = s.execute(
            update(Account)
            .where(Account.login.ilike(login))
            .values(beta_status=status, updated_at=_now())
            .returning(Account)
        ).scalar_one_or_none()
        if row is not None:
            s.expunge(row)
        return row


def delete_account(account_id: int) -> None:
    """The account row; sessions and account_installations cascade."""
    with new_session() as s, s.begin():
        s.execute(delete(Account).where(Account.id == account_id))


def own_personal_installations(account_id: int, login: str) -> list[int]:
    """Installations linked to the account that are its own personal one (GitHub account type
    User, same login): deleting the account erases their data too. Organization installations
    belong to everyone in the org and keep their history."""
    with new_session() as s:
        return list(
            s.scalars(
                select(Installation.id)
                .join(AccountInstallation, AccountInstallation.installation_id == Installation.id)
                .where(
                    AccountInstallation.account_id == account_id,
                    Installation.account_type == "User",
                    Installation.account_login.ilike(login),
                )
            )
        )
