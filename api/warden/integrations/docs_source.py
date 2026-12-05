"""Public documentation fetcher (D-30): the npm registry and raw files on GitHub, nothing else.

Upgrade jobs read a package's official migration guide from here. Only two hosts are ever
contacted, and GitHub URLs are built from a strictly parsed owner/repo, so package metadata cannot
point Warden at an arbitrary address. This is not the GitHub API (that stays in github_app.py):
raw.githubusercontent.com serves public file contents without credentials.
"""

import re
from typing import Protocol
from urllib.parse import quote, urlparse

import httpx

ALLOWED_HOSTS = frozenset({"registry.npmjs.org", "raw.githubusercontent.com"})
MAX_BYTES = 600_000
_GITHUB_REPO = re.compile(r"github\.com[/:]([A-Za-z0-9_.-]+)/([A-Za-z0-9_.-]+?)(?:\.git)?/?$")
_SAFE_PART = re.compile(r"^[A-Za-z0-9_.@/+-]+$")


class DocsFetcher(Protocol):
    def get_text(self, url: str) -> str | None: ...


class HttpDocsFetcher:
    def __init__(self, timeout_s: float = 20.0, client: httpx.Client | None = None) -> None:
        self._client = client or httpx.Client(
            timeout=timeout_s, follow_redirects=False, headers={"User-Agent": "warden-docs"}
        )

    def get_text(self, url: str) -> str | None:
        """The document, or None if it does not exist. Refuses any host outside the allowlist."""
        host = urlparse(url).hostname or ""
        if urlparse(url).scheme != "https" or host not in ALLOWED_HOSTS:
            raise ValueError(f"docs fetch refused for host {host!r}")
        r = self._client.get(url)
        if r.status_code == 404:
            return None
        r.raise_for_status()
        if len(r.content) > MAX_BYTES:
            return r.content[:MAX_BYTES].decode("utf-8", errors="replace")
        return r.text


def npm_metadata_url(package: str, version: str) -> str:
    return f"https://registry.npmjs.org/{quote(package, safe='@')}/{quote(version)}"


def github_repo(repository: object) -> tuple[str, str, str] | None:
    """(owner, repo, directory) from package.json's `repository` field, if it is on GitHub."""
    url, directory = "", ""
    if isinstance(repository, str):
        url = repository
    elif isinstance(repository, dict):
        url = str(repository.get("url", ""))  # pyright: ignore[reportUnknownMemberType, reportUnknownArgumentType]
        directory = str(repository.get("directory", "") or "")  # pyright: ignore[reportUnknownMemberType, reportUnknownArgumentType]
    if url.startswith("github:"):
        url = "github.com/" + url.removeprefix("github:")
    m = _GITHUB_REPO.search(url.strip())
    if m is None:
        return None
    directory = directory.strip("/")
    if directory and (not _SAFE_PART.match(directory) or ".." in directory.split("/")):
        return None
    return m.group(1), m.group(2), directory


def raw_url(owner: str, repo: str, ref: str, path: str) -> str:
    for part in (owner, repo, ref, path):
        if not _SAFE_PART.match(part) or ".." in part:
            raise ValueError(f"unsafe path part {part!r}")
    return f"https://raw.githubusercontent.com/{owner}/{repo}/{quote(ref, safe='@/+')}/{path}"
