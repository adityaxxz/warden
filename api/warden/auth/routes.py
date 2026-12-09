"""Sign-in with the Warden GitHub App (D-11, Checkpoint 3.5).

`/auth/github/login` sends the browser to GitHub with a random `state` (also in a short-lived
cookie). GitHub comes back to `/auth/github/callback` with a code, either from that sign-in (with
`state`) or from installing the app (with `installation_id` and `setup_action`, and no `state`).
The callback trades the code for a user token, reads the user and the app installations GitHub
says they can access, stores the account, installation links and repos, then drops the token.
An `installation_id` in the URL is never trusted: it must be in the user's own list (GitHub's docs
warn the parameter can be spoofed).
"""

import logging
import secrets
import threading
from typing import Annotated, Any

from dbos import DBOS, SetWorkflowID
from fastapi import APIRouter, Cookie, Depends, HTTPException, Request, Response
from fastapi.responses import RedirectResponse

from warden.accounts import store
from warden.accounts.sync import cleanup_workflow_id, installation_cleanup_workflow
from warden.auth import sessions
from warden.auth.guards import CurrentAccount, check_origin, rate_limit
from warden.config import Settings, get_settings
from warden.integrations.github_app import GitHubError, GitHubUserClient

log = logging.getLogger(__name__)
router = APIRouter()

_lock = threading.Lock()
_client: GitHubUserClient | None = None
STATE_MAX_AGE_S = 600


def user_client() -> GitHubUserClient:
    global _client
    with _lock:
        if _client is None:
            try:
                _client = GitHubUserClient.from_settings(get_settings())
            except RuntimeError as e:
                raise HTTPException(503, "sign-in is not configured") from e
        return _client


def set_user_client(client: GitHubUserClient | None) -> None:
    """Tests: a client on a fake GitHub (None restores the real one lazily)."""
    global _client
    with _lock:
        _client = client


def _secure(settings: Settings) -> bool:
    return settings.dashboard_origin.startswith("https://")


def _set_session_cookie(response: Response, raw: str, settings: Settings) -> None:
    response.set_cookie(
        sessions.COOKIE,
        raw,
        max_age=settings.session_days * 86_400,
        httponly=True,
        secure=_secure(settings),
        samesite="lax",
        domain=settings.session_cookie_domain,
        path="/",
    )


@router.get("/auth/github/login", dependencies=[Depends(rate_limit)])
def login() -> RedirectResponse:
    settings = get_settings()
    state = secrets.token_urlsafe(24)
    response = RedirectResponse(user_client().authorize_url(state), status_code=302)
    response.set_cookie(
        sessions.STATE_COOKIE,
        state,
        max_age=STATE_MAX_AGE_S,
        httponly=True,
        secure=_secure(settings),
        samesite="lax",
        path="/auth",
    )
    return response


def sign_in(code: str, installation_id: int | None) -> tuple[int, int]:
    """Store what GitHub says about this user; returns (account ID, installations seen)."""
    settings = get_settings()
    client = user_client()
    token = client.exchange_code(code)
    user = client.user(token)
    installations = client.installations(token)
    ids = {int(i["id"]) for i in installations}
    if installation_id is not None and installation_id not in ids:
        log.warning(
            "installation_id not in the user's installations", extra={"id": installation_id}
        )
        raise HTTPException(403, "that installation is not one of yours")
    github_id = int(user["id"])
    account = store.upsert_account(
        github_id=github_id,
        login=str(user["login"]),
        avatar_url=str(user.get("avatar_url") or ""),
        admin=github_id in settings.admin_ids,
        signups_open=settings.signups_open,
    )
    for inst in installations:
        owner: dict[str, Any] = dict(inst.get("account") or {})
        iid = int(inst["id"])
        store.upsert_installation(
            iid,
            str(owner.get("login", "")),
            str(owner.get("type", "User")),
            inst.get("suspended_at") is not None,
        )
        store.sync_repos(iid, client.installation_repos(token, iid), enable=settings.allowed_repos)
    store.link_account(account.id, ids)
    return account.id, len(ids)


@router.get("/auth/github/callback", dependencies=[Depends(rate_limit)])
def callback(
    code: str | None = None,
    state: str | None = None,
    installation_id: int | None = None,
    setup_action: str | None = None,
    warden_oauth_state: Annotated[str | None, Cookie()] = None,
) -> RedirectResponse:
    settings = get_settings()
    if not code:
        raise HTTPException(400, "missing code: start again from the sign-in page")
    if state is not None:
        if not warden_oauth_state or not secrets.compare_digest(state, warden_oauth_state):
            raise HTTPException(400, "sign-in expired or came from elsewhere; try again")
    elif installation_id is None or setup_action not in ("install", "update"):
        raise HTTPException(400, "missing state: start again from the sign-in page")
    try:
        account_id, seen = sign_in(code, installation_id)
    except GitHubError as e:
        log.warning("github sign-in failed", extra={"status": e.status})
        raise HTTPException(502, "GitHub sign-in failed; try again") from None
    raw = sessions.create(account_id, settings.session_days)
    target = "/repos" if seen else "/connect"
    response = RedirectResponse(settings.dashboard_origin.rstrip("/") + target, status_code=302)
    _set_session_cookie(response, raw, settings)
    response.delete_cookie(sessions.STATE_COOKIE, path="/auth")
    log.info("signed in", extra={"account_id": account_id, "installations": seen})
    return response


@router.post("/auth/logout", status_code=204, dependencies=[Depends(rate_limit)])
def logout(
    request: Request,
    warden_session: Annotated[str | None, Cookie()] = None,
) -> Response:
    check_origin(request)
    sessions.end(warden_session)
    settings = get_settings()
    response = Response(status_code=204)
    response.delete_cookie(sessions.COOKIE, path="/", domain=settings.session_cookie_domain)
    return response


@router.get("/me")
def me(account: CurrentAccount) -> dict[str, Any]:
    return {
        "id": account.id,
        "github_id": account.github_id,
        "login": account.login,
        "avatar_url": account.avatar_url,
        "role": account.role,
        "is_admin": account.role == "admin",
        "beta_status": account.beta_status,
        "installations": store.installation_count(account.id),
    }


@router.post("/auth/logout-everywhere", status_code=204)
def logout_everywhere(account: CurrentAccount) -> Response:
    """Settings: end every session of this account, on every device (Origin checked)."""
    ended = sessions.end_all(account.id)
    log.info("signed out everywhere", extra={"account_id": account.id, "sessions": ended})
    response = Response(status_code=204)
    response.delete_cookie(sessions.COOKIE, path="/", domain=get_settings().session_cookie_domain)
    return response


@router.delete("/me", status_code=204)
def delete_me(account: CurrentAccount) -> Response:
    """Delete the account: its sessions and installation links go with it (cascade). The data of
    the user's own personal installation (repos, jobs, approvals, audit, files) is erased by the
    same durable cleanup an uninstall runs; organization installations keep their history.
    Signing in again creates a fresh account."""
    own = store.own_personal_installations(account.id, account.login)
    for installation_id in own:
        with SetWorkflowID(cleanup_workflow_id(installation_id)):
            DBOS.start_workflow(installation_cleanup_workflow, installation_id)
    store.delete_account(account.id)
    log.info("account deleted", extra={"account_id": account.id, "installations_erased": own})
    response = Response(status_code=204)
    response.delete_cookie(sessions.COOKIE, path="/", domain=get_settings().session_cookie_domain)
    return response
