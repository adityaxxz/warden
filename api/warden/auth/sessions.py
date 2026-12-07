"""Server-side sessions (D-11): 32 random bytes in an HttpOnly cookie, only the sha256 stored.

Deleting the row revokes the session at once. A session lasts `session_days` from sign-in.
"""

import hashlib
import secrets
from datetime import UTC, datetime, timedelta

from sqlalchemy import delete, select, update

from warden.db.models import Account, UserSession
from warden.db.session import new_session

COOKIE = "warden_session"
STATE_COOKIE = "warden_oauth_state"
_TOUCH_EVERY = timedelta(minutes=5)  # last_seen_at is updated at most this often


def _hash(raw: str) -> str:
    return hashlib.sha256(raw.encode()).hexdigest()


def create(account_id: int, days: int) -> str:
    raw = secrets.token_urlsafe(32)
    now = datetime.now(UTC)
    with new_session() as s, s.begin():
        s.add(
            UserSession(
                id_hash=_hash(raw),
                account_id=account_id,
                created_at=now,
                expires_at=now + timedelta(days=days),
                last_seen_at=now,
            )
        )
    return raw


def account_for(raw: str | None) -> Account | None:
    """The signed-in account, or None for a missing, unknown or expired session."""
    if not raw:
        return None
    now = datetime.now(UTC)
    with new_session() as s, s.begin():
        row = s.execute(
            select(UserSession, Account)
            .join(Account, Account.id == UserSession.account_id)
            .where(UserSession.id_hash == _hash(raw))
        ).first()
        if row is None:
            return None
        sess, account = row
        if sess.expires_at <= now:
            s.delete(sess)
            return None
        if now - sess.last_seen_at > _TOUCH_EVERY:
            s.execute(
                update(UserSession)
                .where(UserSession.id_hash == sess.id_hash)
                .values(last_seen_at=now)
            )
        s.expunge(account)
        return account


def end(raw: str | None) -> None:
    if raw:
        with new_session() as s, s.begin():
            s.execute(delete(UserSession).where(UserSession.id_hash == _hash(raw)))


def end_all(account_id: int) -> int:
    """Sign out everywhere (runbook: revoke a user's sessions)."""
    with new_session() as s, s.begin():
        ids = s.scalars(
            delete(UserSession)
            .where(UserSession.account_id == account_id)
            .returning(UserSession.id_hash)
        ).all()
        return len(ids)
