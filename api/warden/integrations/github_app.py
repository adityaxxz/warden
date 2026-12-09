"""GitHub App client (D-21, D-22): app JWT, installation tokens, the dozen endpoints Warden uses.

Tokens: the app signs a 9-minute JWT with its private key, trades it for an installation token
(valid one hour), and caches that until five minutes before expiry; a 401 forces one refresh.
Tokens are never logged and never leave this process (the sandbox gets none, D-07).
"""

import base64
import threading
import time
from collections.abc import Callable
from datetime import datetime
from pathlib import Path
from typing import Any, cast
from urllib.parse import quote

import httpx
import jwt

from warden.config import Settings

_REFRESH_MARGIN_S = 300


class GitHubError(Exception):
    def __init__(self, status: int, message: str) -> None:
        super().__init__(f"GitHub API {status}: {message}")
        self.status = status


def load_private_key(settings: Settings) -> str:
    if settings.github_app_private_key_b64:
        return base64.b64decode(settings.github_app_private_key_b64).decode("utf-8")
    if settings.github_app_private_key_path:
        return Path(settings.github_app_private_key_path).read_text(encoding="utf-8")
    raise RuntimeError("GitHub App key missing: set GITHUB_APP_PRIVATE_KEY_B64 (or _PATH locally)")


class GitHubApp:
    def __init__(
        self,
        app_id: str,
        private_key_pem: str,
        *,
        api_url: str = "https://api.github.com",
        http: httpx.Client | None = None,
        clock: Callable[[], float] = time.time,
    ) -> None:
        self.app_id = app_id
        self._key = private_key_pem
        self.api_url = api_url.rstrip("/")
        self.http = http or httpx.Client(timeout=30)
        self._clock = clock
        self._tokens: dict[int, tuple[str, float]] = {}
        self._lock = threading.Lock()

    @classmethod
    def from_settings(cls, settings: Settings, http: httpx.Client | None = None) -> "GitHubApp":
        if not settings.github_app_id:
            raise RuntimeError("GITHUB_APP_ID is not set")
        return cls(
            settings.github_app_id,
            load_private_key(settings),
            api_url=settings.github_api_url,
            http=http,
        )

    def app_jwt(self) -> str:
        now = int(self._clock())
        claims = {"iat": now - 60, "exp": now + 540, "iss": self.app_id}
        return jwt.encode(claims, self._key, algorithm="RS256")

    def installation_token(self, installation_id: int, *, force: bool = False) -> str:
        with self._lock:
            cached = self._tokens.get(installation_id)
            if cached and not force and cached[1] - _REFRESH_MARGIN_S > self._clock():
                return cached[0]
            r = self.http.post(
                f"{self.api_url}/app/installations/{installation_id}/access_tokens",
                headers=_headers(self.app_jwt()),
            )
            if r.status_code != 201:
                raise GitHubError(r.status_code, _message(r))
            body: dict[str, Any] = r.json()
            expires = datetime.fromisoformat(str(body["expires_at"]).replace("Z", "+00:00"))
            self._tokens[installation_id] = (str(body["token"]), expires.timestamp())
            return str(body["token"])

    # --- webhook deliveries (D-24): the app's own log of what GitHub sent and how it went ------

    def deliveries(self, *, max_pages: int = 5, per_page: int = 100) -> list[dict[str, Any]]:
        """Recent deliveries, newest first, following GitHub's cursor pagination."""
        url: str | None = f"{self.api_url}/app/hook/deliveries?per_page={per_page}"
        out: list[dict[str, Any]] = []
        for _ in range(max_pages):
            if url is None:
                break
            r = self.http.get(url, headers=_headers(self.app_jwt()))
            if r.status_code != 200:
                raise GitHubError(r.status_code, _message(r))
            page: list[dict[str, Any]] = r.json()
            out.extend(page)
            url = r.links.get("next", {}).get("url")
        return out

    def redeliver(self, delivery_id: int) -> None:
        r = self.http.post(
            f"{self.api_url}/app/hook/deliveries/{delivery_id}/attempts",
            headers=_headers(self.app_jwt()),
        )
        if r.status_code not in (200, 202):
            raise GitHubError(r.status_code, _message(r))

    def repo(self, full_name: str, installation_id: int) -> "RepoClient":
        return RepoClient(self, full_name, installation_id)


def _headers(token: str) -> dict[str, str]:
    return {
        "Authorization": f"Bearer {token}",
        "Accept": "application/vnd.github+json",
        "X-GitHub-Api-Version": "2022-11-28",
        "User-Agent": "warden-app",
    }


def _message(r: httpx.Response) -> str:
    try:
        return str(r.json().get("message", r.text))[:300]
    except ValueError:
        return r.text[:300]


class RepoClient:
    """Calls scoped to one repository, authenticated as the app's installation."""

    def __init__(self, app: GitHubApp, full_name: str, installation_id: int) -> None:
        self.app = app
        self.full_name = full_name
        self.installation_id = installation_id

    def _call(
        self,
        method: str,
        path: str,
        *,
        json: Any = None,  # noqa: ANN401  (any JSON body)
        params: dict[str, Any] | None = None,
        allow_404: bool = False,
    ) -> Any:  # noqa: ANN401  (GitHub's JSON; callers annotate the shape they use)
        url = f"{self.app.api_url}/repos/{self.full_name}{path}"
        for attempt in (1, 2):
            token = self.app.installation_token(self.installation_id, force=attempt == 2)
            r = self.app.http.request(
                method, url, json=json, params=params, headers=_headers(token)
            )
            if r.status_code == 401 and attempt == 1:
                continue  # token revoked or expired early: refresh once
            if r.status_code == 404 and allow_404:
                return None
            if r.status_code >= 400:
                raise GitHubError(r.status_code, _message(r))
            return r.json() if r.content else None
        raise AssertionError("unreachable")

    # --- pull requests and comments ---------------------------------------------------------

    def get_pull(self, number: int) -> dict[str, Any]:
        return self._call("GET", f"/pulls/{number}")

    def find_open_pull(self, head_branch: str) -> dict[str, Any] | None:
        owner = self.full_name.split("/")[0]
        pulls: list[dict[str, Any]] = self._call(
            "GET", "/pulls", params={"state": "open", "head": f"{owner}:{head_branch}"}
        )
        return pulls[0] if pulls else None

    def create_pull(self, *, head: str, base: str, title: str, body: str) -> dict[str, Any]:
        return self._call(
            "POST", "/pulls", json={"head": head, "base": base, "title": title, "body": body}
        )

    def issue_comments(self, number: int, *, max_pages: int = 5) -> list[dict[str, Any]]:
        out: list[dict[str, Any]] = []
        for page in range(1, max_pages + 1):
            batch: list[dict[str, Any]] = self._call(
                "GET", f"/issues/{number}/comments", params={"per_page": 100, "page": page}
            )
            out.extend(batch)
            if len(batch) < 100:
                break
        return out

    def create_issue_comment(self, number: int, body: str) -> dict[str, Any]:
        return self._call("POST", f"/issues/{number}/comments", json={"body": body})

    def check_suites(self, sha: str) -> list[dict[str, Any]]:
        body: dict[str, Any] = self._call(
            "GET", f"/commits/{sha}/check-suites", params={"per_page": 100}
        )
        suites: list[dict[str, Any]] = body.get("check_suites", [])
        return suites

    # --- people --------------------------------------------------------------------------------

    def collaborator_role(self, login: str) -> str:
        """The user's role on this repo: admin, maintain, write, triage, read or none (D-31
        amendment: only the first three may decide approvals). Needs only Metadata read."""
        data = self._call(
            "GET", f"/collaborators/{quote(login, safe='')}/permission", allow_404=True
        )
        if not isinstance(data, dict):
            return "none"
        found = cast(dict[str, Any], data)
        return str(found.get("role_name") or found.get("permission") or "none")

    # --- contents and git data --------------------------------------------------------------

    def file_text(self, path: str, ref: str | None) -> str | None:
        """A file's text at `ref`; None means the repository's default branch."""
        body: dict[str, Any] | None = self._call(
            "GET", f"/contents/{path}", params={"ref": ref} if ref else None, allow_404=True
        )
        if body is None:
            return None
        return base64.b64decode(str(body.get("content", ""))).decode("utf-8")

    def get_ref(self, branch: str) -> str | None:
        body: dict[str, Any] | None = self._call("GET", f"/git/ref/heads/{branch}", allow_404=True)
        return str(body["object"]["sha"]) if body else None

    def create_ref(self, branch: str, sha: str) -> None:
        self._call("POST", "/git/refs", json={"ref": f"refs/heads/{branch}", "sha": sha})

    def update_ref(self, branch: str, sha: str) -> None:
        self._call("PATCH", f"/git/refs/heads/{branch}", json={"sha": sha, "force": False})

    def commit_tree(self, sha: str) -> str:
        body: dict[str, Any] = self._call("GET", f"/git/commits/{sha}")
        return str(body["tree"]["sha"])

    def create_blob(self, content: str) -> str:
        body: dict[str, Any] = self._call(
            "POST", "/git/blobs", json={"content": content, "encoding": "utf-8"}
        )
        return str(body["sha"])

    def create_tree(self, base_tree: str, files: dict[str, str]) -> str:
        entries = [
            {"path": path, "mode": "100644", "type": "blob", "sha": blob}
            for path, blob in sorted(files.items())
        ]
        body: dict[str, Any] = self._call(
            "POST", "/git/trees", json={"base_tree": base_tree, "tree": entries}
        )
        return str(body["sha"])

    def create_commit(self, *, message: str, tree: str, parent: str) -> str:
        body: dict[str, Any] = self._call(
            "POST", "/git/commits", json={"message": message, "tree": tree, "parents": [parent]}
        )
        return str(body["sha"])


# --- user OAuth (D-11, Checkpoint 3.5) -----------------------------------------------------------


class GitHubUserClient:
    """The GitHub App's user authorization: trade the callback's code for a user token, then read
    who the user is and which of this app's installations (and their repos) they can access.
    The token lives only inside one sign-in; Warden never stores it."""

    def __init__(
        self,
        client_id: str,
        client_secret: str,
        *,
        api_url: str = "https://api.github.com",
        oauth_url: str = "https://github.com",
        http: httpx.Client | None = None,
    ) -> None:
        self.client_id = client_id
        self._secret = client_secret
        self.api_url = api_url.rstrip("/")
        self.oauth_url = oauth_url.rstrip("/")
        self.http = http or httpx.Client(timeout=30)

    @classmethod
    def from_settings(
        cls, settings: Settings, http: httpx.Client | None = None
    ) -> "GitHubUserClient":
        if not settings.github_app_client_id or not settings.github_app_client_secret:
            raise RuntimeError("GITHUB_APP_CLIENT_ID and GITHUB_APP_CLIENT_SECRET are not set")
        return cls(
            settings.github_app_client_id,
            settings.github_app_client_secret,
            api_url=settings.github_api_url,
            oauth_url=settings.github_oauth_url,
            http=http,
        )

    def authorize_url(self, state: str) -> str:
        query = httpx.QueryParams({"client_id": self.client_id, "state": state})
        return f"{self.oauth_url}/login/oauth/authorize?{query}"

    def exchange_code(self, code: str) -> str:
        r = self.http.post(
            f"{self.oauth_url}/login/oauth/access_token",
            data={"client_id": self.client_id, "client_secret": self._secret, "code": code},
            headers={"Accept": "application/json", "User-Agent": "warden-app"},
        )
        body: dict[str, Any] = r.json() if r.status_code == 200 else {}
        token = body.get("access_token")
        if not token:
            # GitHub answers 200 with {"error": ...} for a bad or reused code
            raise GitHubError(r.status_code, str(body.get("error", _message(r)))[:200])
        return str(token)

    def _get(self, token: str, path: str, **params: Any) -> Any:  # noqa: ANN401
        r = self.http.get(f"{self.api_url}{path}", headers=_headers(token), params=params)
        if r.status_code != 200:
            raise GitHubError(r.status_code, _message(r))
        return r.json()

    def user(self, token: str) -> dict[str, Any]:
        return dict(self._get(token, "/user"))

    def _pages(self, token: str, path: str, key: str, max_pages: int = 10) -> list[dict[str, Any]]:
        out: list[dict[str, Any]] = []
        for page in range(1, max_pages + 1):
            batch: list[dict[str, Any]] = list(
                self._get(token, path, per_page=100, page=page).get(key, [])
            )
            out.extend(batch)
            if len(batch) < 100:
                break
        return out

    def installations(self, token: str) -> list[dict[str, Any]]:
        """This app's installations the user can access (GitHub decides, not the callback URL)."""
        return self._pages(token, "/user/installations", "installations")

    def installation_repos(self, token: str, installation_id: int) -> list[dict[str, Any]]:
        return self._pages(
            token, f"/user/installations/{installation_id}/repositories", "repositories"
        )
