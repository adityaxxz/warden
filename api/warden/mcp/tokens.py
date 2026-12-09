"""Per-account API tokens for MCP clients (D-12). The only access to `api_tokens`.

A token is `wdn_` plus 32 random bytes (URL-safe). Only its sha256 is stored; the plain token is
returned once, at creation. A blocked or deleted account's tokens stop working with it.
"""

import hashlib
import secrets
from dataclasses import dataclass
from datetime import datetime

from sqlalchemy import func, select, update

from warden.db.models import Account, ApiToken
from warden.db.session import new_session

PREFIX = "wdn_"
MAX_ACTIVE = 5


@dataclass(frozen=True)
class TokenView:
    id: int
    name: str
    prefix: str
    created_at: datetime
    last_used_at: datetime | None

    def as_dict(self) -> dict[str, object]:
        return {
            "id": self.id,
            "name": self.name,
            "prefix": self.prefix,
            "created_at": self.created_at.isoformat(),
            "last_used_at": self.last_used_at.isoformat() if self.last_used_at else None,
        }


def _hash(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def _view(t: ApiToken) -> TokenView:
    return TokenView(t.id, t.name, t.prefix, t.created_at, t.last_used_at)


class TooManyTokens(Exception):
    pass


def create(account_id: int, name: str) -> tuple[str, TokenView]:
    """A new token for the account: (the plain token, shown once; its view)."""
    plain = PREFIX + secrets.token_urlsafe(32)
    with new_session() as s, s.begin():
        active = s.scalar(
            select(func.count())
            .select_from(ApiToken)
            .where(ApiToken.account_id == account_id, ApiToken.revoked_at.is_(None))
        )
        if (active or 0) >= MAX_ACTIVE:
            raise TooManyTokens(f"at most {MAX_ACTIVE} active tokens; revoke one first")
        row = ApiToken(
            account_id=account_id,
            name=name.strip()[:60],
            token_hash=_hash(plain),
            prefix=plain[:12],
        )
        s.add(row)
        s.flush()
        view = _view(row)
    return plain, view


def active(account_id: int) -> list[TokenView]:
    with new_session() as s:
        rows = s.scalars(
            select(ApiToken)
            .where(ApiToken.account_id == account_id, ApiToken.revoked_at.is_(None))
            .order_by(ApiToken.created_at.desc())
        ).all()
        return [_view(r) for r in rows]


def revoke(account_id: int, token_id: int) -> bool:
    with new_session() as s, s.begin():
        res = s.execute(
            update(ApiToken)
            .where(
                ApiToken.id == token_id,
                ApiToken.account_id == account_id,
                ApiToken.revoked_at.is_(None),
            )
            .values(revoked_at=func.now())
            .returning(ApiToken.id)
        )
        return res.scalar_one_or_none() is not None


def account_for(token: str | None) -> Account | None:
    """The account a live token belongs to (and stamps its last use), or None. Blocked accounts
    get None: a token never outlives the account's access."""
    if not token or not token.startswith(PREFIX):
        return None
    with new_session() as s, s.begin():
        row = s.execute(
            select(ApiToken, Account)
            .join(Account, Account.id == ApiToken.account_id)
            .where(ApiToken.token_hash == _hash(token), ApiToken.revoked_at.is_(None))
        ).first()
        if row is None:
            return None
        tok, account = row
        if account.beta_status == "blocked":
            return None
        tok.last_used_at = func.now()  # pyright: ignore[reportAttributeAccessIssue]
        s.expunge(account)
        return account
