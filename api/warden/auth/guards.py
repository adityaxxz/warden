"""Request guards for signed-in routes (D-11, D-20 amendment).

- `current_account`: the session cookie must name a live session (else 401).
- CSRF: a request that changes something (any method but GET/HEAD/OPTIONS) must carry an
  `Origin` equal to DASHBOARD_ORIGIN (else 403). SameSite=Lax already keeps the cookie off
  cross-site POSTs; this is the second lock.
- `rate_limit`: a small per-IP window on /auth/* (in memory; one API process, D-17).
"""

import threading
import time
from collections import deque
from typing import Annotated

from fastapi import Cookie, Depends, HTTPException, Request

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
