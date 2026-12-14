"""Request guards for signed-in routes (D-11, D-20 amendment).

- `current_account`: the session cookie must name a live session (else 401).
- CSRF: a request that changes something (any method but GET/HEAD/OPTIONS) must carry an
  `Origin` equal to DASHBOARD_ORIGIN (else 403). SameSite=Lax already keeps the cookie off
  cross-site POSTs; this is the second lock.
- `current_viewer` (3.6): the bearer key (admin scripts, D-20) or a signed-in account. Routes
  shared by both take it and pass it to the tenant data layer.
- `current_admin` (3.9): a signed-in admin or the bearer key; 404 for everyone else.
- `rate_limit`: a small per-IP window on /auth/* (in memory; one API process, D-17).
"""

import secrets
import threading
import time
from collections import deque
from typing import Annotated

from fastapi import Cookie, Depends, HTTPException, Request
from fastapi.security import HTTPAuthorizationCredentials

from warden.accounts.tenant import ADMIN, Viewer
from warden.api_auth import bearer_scheme, require_api_key
from warden.auth import sessions
from warden.config import get_settings
from warden.db.models import Account

SAFE_METHODS = frozenset({"GET", "HEAD", "OPTIONS"})


def check_origin(request: Request) -> None:
    if request.method in SAFE_METHODS:
        return
    if request.headers.get("origin") != get_settings().dashboard_origin.rstrip("/"):
        raise HTTPException(403, "cross-origin request refused")


def current_account(
    request: Request,
    warden_session: Annotated[str | None, Cookie()] = None,
) -> Account:
    account = sessions.account_for(warden_session)
    if account is None:
        raise HTTPException(401, "not signed in")
    check_origin(request)
    return account


CurrentAccount = Annotated[Account, Depends(current_account)]


def current_viewer(
    request: Request,
    creds: Annotated[HTTPAuthorizationCredentials | None, Depends(bearer_scheme)],
    warden_session: Annotated[str | None, Cookie()] = None,
) -> Viewer:
    """A bearer key wins (admin; a wrong key is 401), then the session cookie (an account, with
    the CSRF check); with neither, only local development without a key gets in (D-20)."""
    if creds is None and warden_session is not None:
        account = current_account(request, warden_session)
        return Viewer(account.id, account.login)
    require_api_key(creds)
    return ADMIN


CurrentViewer = Annotated[Viewer, Depends(current_viewer)]


def current_admin(
    request: Request,
    creds: Annotated[HTTPAuthorizationCredentials | None, Depends(bearer_scheme)],
    warden_session: Annotated[str | None, Cookie()] = None,
) -> str:
    """Admin routes (3.9): a signed-in admin (ADMIN_GITHUB_IDS, with the CSRF check) or the bearer
    key. Everyone else gets 404, so the routes do not show they exist. Returns who acted."""
    if creds is None and warden_session is not None:
        account = sessions.account_for(warden_session)
        if account is None or account.role != "admin":
            raise HTTPException(404, "Not Found")
        check_origin(request)
        return account.login
    try:
        require_api_key(creds)
    except HTTPException as e:
        raise HTTPException(404, "Not Found") from e
    return "api-key"


CurrentAdmin = Annotated[str, Depends(current_admin)]


def current_eval_reader(
    request: Request,
    creds: Annotated[HTTPAuthorizationCredentials | None, Depends(bearer_scheme)],
    warden_session: Annotated[str | None, Cookie()] = None,
) -> str:
    """Eval read routes (D-45): an admin, or the read-only eval key the scheduled watcher holds.
    That key opens only the routes that use this guard; everywhere else it is a wrong key (404)."""
    key = get_settings().warden_eval_read_key
    if (
        key
        and creds is not None
        and secrets.compare_digest(creds.credentials.encode(), key.encode())
    ):
        return "eval-reader"
    return current_admin(request, creds, warden_session)


EvalReader = Annotated[str, Depends(current_eval_reader)]


def client_ip(request: Request) -> str:
    """Caddy appends the real client address to X-Forwarded-For; take that last entry."""
    forwarded = request.headers.get("x-forwarded-for", "")
    if forwarded:
        return forwarded.split(",")[-1].strip()
    return request.client.host if request.client else "unknown"


class RateLimiter:
    def __init__(self) -> None:
        self._hits: dict[str, deque[float]] = {}
        self._lock = threading.Lock()

    def allow(self, key: str, limit: int, window_s: float = 60.0) -> bool:
        now = time.monotonic()
        with self._lock:
            hits = self._hits.setdefault(key, deque())
            while hits and now - hits[0] > window_s:
                hits.popleft()
            if len(hits) >= limit:
                return False
            hits.append(now)
            if len(self._hits) > 10_000:  # forget idle clients
                for k in [k for k, v in self._hits.items() if not v]:
                    del self._hits[k]
            return True

    def reset(self) -> None:
        with self._lock:
            self._hits.clear()


limiter = RateLimiter()


def rate_limit(request: Request) -> None:
    if not limiter.allow(client_ip(request), get_settings().auth_rate_limit_per_minute):
        raise HTTPException(429, "too many requests; try again in a minute")
