"""MCP server end to end (Checkpoint 4.4, D-12): the real app's `/mcp` mount, driven by the MCP
SDK's own client in-process (the way Claude connects over the network), per-account tokens."""

import asyncio
import contextlib
import json
import time

import httpx
import httpx2
import pytest
from mcp.client import Client
from mcp.client.streamable_http import streamable_http_client
from mcp.types import CallToolResult

from warden.accounts import store
from warden.mcp import tokens
from warden.mcp.server import mcp

pytestmark = pytest.mark.integration

BASE = "http://testserver"
TOOLS = {
    "list_jobs",
    "get_job_status",
    "list_pending_approvals",
    "resolve_approval",
    "start_upgrade_job",
}


def _client(app: object, token: str) -> Client:
    http = httpx2.AsyncClient(
        transport=httpx2.ASGITransport(app=app),  # pyright: ignore[reportArgumentType]
        base_url=BASE,
        headers={"authorization": f"Bearer {token}"},
    )
    return Client(streamable_http_client(f"{BASE}/mcp/", http_client=http))


def _text(result: CallToolResult) -> str:
    return json.dumps(result.model_dump(mode="json"))


def test_tokens_gate_the_endpoint_and_tools_see_only_the_account(dbos_runtime: None) -> None:
    from warden.main import app  # the real mount, as production serves it

    n = time.time_ns() % 10**9
    account = store.upsert_account(github_id=n, login=f"mcp{n}", avatar_url="", admin=False)
    plain, view = tokens.create(account.id, "laptop")
    assert plain.startswith("wdn_") and view.prefix == plain[:12]
    revoked, rview = tokens.create(account.id, "old")
    assert tokens.revoke(account.id, rview.id)
    assert not tokens.revoke(account.id + 1, view.id)  # another account cannot revoke it

    async def run() -> None:
        async with mcp.session_manager.run():
            raw = httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url=BASE)
            async with raw:
                for bad in (None, "wdn_wrong", revoked):
                    headers = {"authorization": f"Bearer {bad}"} if bad else {}
                    r = await raw.post("/mcp/", json={}, headers=headers)
                    assert r.status_code == 401, (bad, r.text)
                    assert r.headers["www-authenticate"].startswith("Bearer")

            async with _client(app, plain) as c:
                assert {t.name for t in (await c.list_tools()).tools} == TOOLS
                listed = await c.call_tool("list_jobs", {})
                assert not listed.is_error, _text(listed)
                missing = await c.call_tool("get_job_status", {"job_id": "up-not-mine"})
                assert missing.is_error and "no job up-not-mine that you can see" in _text(missing)
                refused = await c.call_tool("start_upgrade_job", {"repo": "o/r", "pr_number": 1})
                assert refused.is_error and "not one of your enabled repositories" in _text(refused)
                nothing = await c.call_tool(
                    "resolve_approval", {"job_id": "up-not-mine", "decision": "approve"}
                )
                assert nothing.is_error

            with contextlib.suppress(Exception):  # a revoked token never gets a session
                async with _client(app, revoked) as c:
                    await c.list_tools()
                    raise AssertionError("a revoked token listed tools")

    asyncio.run(run())
    assert [t.name for t in tokens.active(account.id)] == ["laptop"]
    assert tokens.active(account.id)[0].last_used_at is not None
