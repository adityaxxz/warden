"""In-memory GitHub for tests: the endpoints `warden.integrations.github_app` calls, served through
httpx.MockTransport. Blobs, trees and commits are content-addressed like git, refs only move
forward, and every create is counted so tests can assert "exactly once"."""

import base64
import hashlib
import json
import re
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any

import httpx
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa

from warden.integrations.github_app import GitHubApp


def make_private_key() -> str:
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    return key.private_bytes(
        serialization.Encoding.PEM,
        serialization.PrivateFormat.PKCS8,
        serialization.NoEncryption(),
    ).decode()


def _sha(*parts: str) -> str:
    return hashlib.sha1("\0".join(parts).encode()).hexdigest()  # noqa: S324  (fake object ids)


@dataclass
class FakeGitHub:
    repo: str
    pulls: dict[int, dict[str, Any]] = field(default_factory=dict[int, dict[str, Any]])
    files: dict[str, dict[str, str]] = field(default_factory=dict[str, dict[str, str]])  # ref->path
    refs: dict[str, str] = field(default_factory=dict[str, str])  # branch -> commit sha
    commits: dict[str, dict[str, Any]] = field(default_factory=dict[str, dict[str, Any]])
    trees: dict[str, dict[str, str]] = field(default_factory=dict[str, dict[str, str]])
    blobs: dict[str, str] = field(default_factory=dict[str, str])
    comments: dict[int, list[dict[str, Any]]] = field(
        default_factory=dict[int, list[dict[str, Any]]]
    )
    created: dict[str, int] = field(default_factory=dict[str, int])
    tokens_issued: int = 0
    fail_next_with_401: bool = False
    # CI conclusion the check-suites API reports for commits Warden created (None: no suite yet).
    ci_for_pushes: str | None = None
    # A GitHub Actions suite exists for Warden's commits but never completes.
    ci_pending_for_pushes: bool = False
    deliveries: list[dict[str, Any]] = field(default_factory=list[dict[str, Any]])  # newest first
    redelivered: list[int] = field(default_factory=list[int])
    # login -> repo role for the collaborator permission endpoint (D-31 amendment); default read.
    roles: dict[str, str] = field(default_factory=dict[str, str])
    clock: Callable[[], float] = time.time  # token expiry follows the client's clock in tests

    def seed_commit(self, sha: str, files: dict[str, str]) -> None:
        tree = _sha("tree", json.dumps(files, sort_keys=True))
        self.trees[tree] = dict(files)
        self.commits[sha] = {"tree": tree, "parent": None, "message": "seed"}

    def count(self, kind: str) -> int:
        return self.created.get(kind, 0)

    def _bump(self, kind: str) -> None:
        self.created[kind] = self.created.get(kind, 0) + 1

    # --- transport --------------------------------------------------------------------------

    def app(self, private_key: str) -> GitHubApp:
        return GitHubApp(
            "12345",
            private_key,
            api_url="https://api.github.test",
            http=httpx.Client(transport=httpx.MockTransport(self.handle)),
        )

    def handle(self, request: httpx.Request) -> httpx.Response:
        path, method = request.url.path, request.method
        auth = request.headers.get("authorization", "")
        m = re.fullmatch(r"/app/installations/(\d+)/access_tokens", path)
        if m and method == "POST":
            self.tokens_issued += 1
            now = datetime.fromtimestamp(self.clock(), UTC)
            expires = (now + timedelta(hours=1)).isoformat().replace("+00:00", "Z")
            return httpx.Response(
                201, json={"token": f"ghs_{self.tokens_issued}", "expires_at": expires}
            )
        if path.startswith("/app/hook/deliveries"):
            if not auth.startswith("Bearer ey"):  # app JWT, not an installation token
                return httpx.Response(401, json={"message": "A JSON web token is required"})
            return self._deliveries(method, path, request.url.params)
        prefix = f"/repos/{self.repo}"
        if not path.startswith(prefix):
            return httpx.Response(404, json={"message": "Not Found"})
        if not auth.startswith("Bearer ghs_"):
            return httpx.Response(401, json={"message": "Bad credentials"})
        if self.fail_next_with_401:
            self.fail_next_with_401 = False
            return httpx.Response(401, json={"message": "token expired"})
        rest = path[len(prefix) :]
        body: dict[str, Any] = json.loads(request.content) if request.content else {}
        return self._repo_call(method, rest, request.url.params, body)

    def _deliveries(self, method: str, path: str, params: httpx.QueryParams) -> httpx.Response:
        if m := re.fullmatch(r"/app/hook/deliveries/(\d+)/attempts", path):
            self.redelivered.append(int(m.group(1)))
            return httpx.Response(202, json={})
        per_page = int(params.get("per_page", "30"))
        start = int(params.get("cursor", "0"))
        page = self.deliveries[start : start + per_page]
        headers: dict[str, str] = {}
        if start + per_page < len(self.deliveries):
            query = f"per_page={per_page}&cursor={start + per_page}"
            nxt = f"https://api.github.test/app/hook/deliveries?{query}"
            headers["Link"] = f'<{nxt}>; rel="next"'
        return httpx.Response(200, json=page, headers=headers)

    def _repo_call(
        self, method: str, rest: str, params: httpx.QueryParams, body: dict[str, Any]
    ) -> httpx.Response:
        ok = httpx.Response
        if m := re.fullmatch(r"/collaborators/([^/]+)/permission", rest):
            role = self.roles.get(m.group(1), "read")
            legacy = {"maintain": "write", "triage": "read"}.get(role, role)
            return ok(200, json={"permission": legacy, "role_name": role})
        if m := re.fullmatch(r"/pulls/(\d+)", rest):
            pr = self.pulls.get(int(m.group(1)))
            return ok(200, json=pr) if pr else ok(404, json={"message": "Not Found"})
        if rest == "/pulls" and method == "GET":
            head = params.get("head", "").split(":", 1)[-1]
            found = [
                p for p in self.pulls.values() if p["head"]["ref"] == head and p["state"] == "open"
            ]
            return ok(200, json=found)
        if rest == "/pulls" and method == "POST":
            number = max(self.pulls, default=0) + 1
            self.pulls[number] = {
                "number": number,
                "state": "open",
                "title": body["title"],
                "body": body["body"],
                "user": {"login": "warden-adra[bot]"},
                "head": {"ref": body["head"], "sha": self.refs[body["head"]]},
                "base": {"ref": body["base"], "repo": {"default_branch": body["base"]}},
                "html_url": f"https://github.com/{self.repo}/pull/{number}",
            }
            self._bump("pulls")
            return ok(201, json=self.pulls[number])
        if m := re.fullmatch(r"/issues/(\d+)/comments", rest):
            n = int(m.group(1))
            if method == "GET":
                page = int(params.get("page", "1"))
                return ok(200, json=self.comments.get(n, [])[(page - 1) * 100 : page * 100])
            c = {
                "id": len(self.comments.get(n, [])) + 1,
                "body": body["body"],
                "html_url": f"https://github.com/{self.repo}/pull/{n}#comment",
            }
            self.comments.setdefault(n, []).append(c)
            self._bump("comments")
            return ok(201, json=c)
        if m := re.fullmatch(r"/commits/([0-9a-f]+)/check-suites", rest):
            commit = self.commits.get(m.group(1))
            suites: list[dict[str, Any]] = []
            ours = commit is not None and commit["parent"] is not None
            if ours and self.ci_for_pushes:
                suites.append(
                    {
                        "app": {"slug": "github-actions"},
                        "status": "completed",
                        "conclusion": self.ci_for_pushes,
                    }
                )
            elif ours and self.ci_pending_for_pushes:
                suites.append({"app": {"slug": "github-actions"}, "status": "in_progress"})
            if ours:
                suites.append({"app": {"slug": "vercel"}, "status": "queued"})  # other apps' noise
            return ok(200, json={"total_count": len(suites), "check_suites": suites})
        if m := re.fullmatch(r"/contents/(.+)", rest):
            # No ref: the default branch, like GitHub.
            text = self.files.get(params.get("ref") or "main", {}).get(m.group(1))
            if text is None:
                return ok(404, json={"message": "Not Found"})
            return ok(200, json={"content": base64.b64encode(text.encode()).decode()})
        if m := re.fullmatch(r"/git/ref/heads/(.+)", rest):
            sha = self.refs.get(m.group(1))
            return ok(200, json={"object": {"sha": sha}}) if sha else ok(404, json={})
        if rest == "/git/refs" and method == "POST":
            branch = body["ref"].removeprefix("refs/heads/")
            if branch in self.refs:
                return ok(422, json={"message": "Reference already exists"})
            self.refs[branch] = body["sha"]
            return ok(201, json={"ref": body["ref"]})
        if (m := re.fullmatch(r"/git/refs/heads/(.+)", rest)) and method == "PATCH":
            branch, new = m.group(1), body["sha"]
            if self.commits[new]["parent"] != self.refs.get(branch):
                return ok(422, json={"message": "Update is not a fast forward"})
            self.refs[branch] = new
            return ok(200, json={})
        if m := re.fullmatch(r"/git/commits/([0-9a-f]+)", rest):
            commit = self.commits.get(m.group(1))
            return ok(200, json={"tree": {"sha": commit["tree"]}}) if commit else ok(404, json={})
        if rest == "/git/blobs":
            sha = _sha("blob", body["content"])
            self.blobs[sha] = body["content"]
            return ok(201, json={"sha": sha})
        if rest == "/git/trees":
            files = dict(self.trees[body["base_tree"]])
            files.update({e["path"]: self.blobs[e["sha"]] for e in body["tree"]})
            sha = _sha("tree", json.dumps(files, sort_keys=True))
            self.trees[sha] = files
            return ok(201, json={"sha": sha})
        if rest == "/git/commits" and method == "POST":
            self._bump("commits")
            sha = _sha(
                "commit",
                body["message"],
                body["tree"],
                *body["parents"],
                str(self.count("commits")),
            )
            self.commits[sha] = {
                "tree": body["tree"],
                "parent": body["parents"][0],
                "message": body["message"],
            }
            return ok(201, json={"sha": sha})
        return ok(404, json={"message": f"fake GitHub: no route for {method} {rest}"})
