"""Who is asking, and the database session that goes with it (D-31).

Two guards keep one account out of another's data:
1. The tenant data layer (`warden/accounts/jobs.py`, `store.py`) filters every query by the
   account's installations.
2. Row-level security: a tenant transaction runs as the NOLOGIN role `warden_tenant` with the
   account in `warden.account_id` (migration 0012), so even a query that forgot its filter only
   sees that account's rows. `SET LOCAL` and `set_config(..., true)` end with the transaction, so
   a pooled connection never carries one request's account into the next.

Admin (the bearer key, D-20) and Warden's own work use the owner role: no tenant, every row.
"""

from collections.abc import Generator
from contextlib import contextmanager
from dataclasses import dataclass

from sqlalchemy import Select, select, text
from sqlalchemy.orm import Session

from warden.db.models import AccountInstallation
from warden.db.session import new_session

TENANT_ROLE = "warden_tenant"


@dataclass(frozen=True)
class Viewer:
    """A signed-in account, or the admin (account_id None: the bearer key sees every job)."""

    account_id: int | None
    login: str

    @property
    def admin(self) -> bool:
        return self.account_id is None


ADMIN = Viewer(None, "admin")


@contextmanager
def tenant_session(account_id: int) -> Generator[Session]:
    """One transaction as the account: row-level security on, committed on success."""
    with new_session() as s, s.begin():
        s.execute(text(f"SET LOCAL ROLE {TENANT_ROLE}"))
        s.execute(
            text("SELECT set_config('warden.account_id', :account, true)"),
            {"account": str(account_id)},
        )
        yield s


@contextmanager
def scoped_session(viewer: Viewer) -> Generator[Session]:
    if viewer.account_id is None:
        with new_session() as s, s.begin():
            yield s
    else:
        with tenant_session(viewer.account_id) as s:
            yield s


def visible_installations(account_id: int) -> Select[int]:
    """The first guard's filter: installations GitHub said this account can access."""
    return select(AccountInstallation.installation_id).where(
        AccountInstallation.account_id == account_id
    )
