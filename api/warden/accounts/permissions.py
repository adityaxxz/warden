"""Who may decide an approval (D-31 amendment, Checkpoint 3.6).

Seeing a job follows GitHub's installation list, which includes people with only read access.
Deciding needs write, maintain or admin on the job's repository: the same people GitHub would let
push there themselves. Warden asks GitHub at the moment of every decision, with the app's own
token (Metadata read), so revoked access counts at once and no user token is ever stored. If
GitHub cannot answer, the decision is refused (fail closed).

Pages only show the approve and reject buttons; for that a 60-second cache is enough.
"""

import threading
import time
from collections.abc import Callable

DECIDERS = frozenset({"admin", "maintain", "write"})
DISPLAY_CACHE_S = 60.0

RoleLookup = Callable[[str, str, int], str]  # (login, owner/repo, installation_id) -> role

_lookup: RoleLookup | None = None
_cache: dict[tuple[str, str], tuple[str, float]] = {}
_lock = threading.Lock()


def _github_role(login: str, repo: str, installation_id: int) -> str:
    # Imported here: warden.upgrade imports the accounts store, so a top-level import would cycle.
    from warden.upgrade.workflow import github_app

    return github_app().repo(repo, installation_id).collaborator_role(login)


def set_role_lookup(lookup: RoleLookup | None) -> None:
    """Tests: answer role questions without GitHub (None restores GitHub)."""
    global _lookup
    with _lock:
        _lookup = lookup
        _cache.clear()


def role(login: str, repo: str, installation_id: int, *, fresh: bool) -> str:
    """The user's role on the repo. `fresh` (every decision) always asks GitHub; GitHub errors
    propagate so the caller can refuse."""
    key = (login.lower(), repo.lower())
    now = time.monotonic()
    if not fresh:
        with _lock:
            hit = _cache.get(key)
        if hit and hit[1] > now:
            return hit[0]
    found = (_lookup or _github_role)(login, repo, installation_id)
    with _lock:
        _cache[key] = (found, now + DISPLAY_CACHE_S)
    return found


def may_decide(login: str, repo: str, installation_id: int, *, fresh: bool) -> bool:
    return role(login, repo, installation_id, fresh=fresh) in DECIDERS
