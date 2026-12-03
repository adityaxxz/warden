"""Live sandbox test (D-07): ONE real E2B sandbox for about 2 to 3 minutes. Spends E2B credit
(roughly $0.005), no LLM. Skipped unless WARDEN_LIVE_E2B=1; never runs in CI.

    WARDEN_LIVE_E2B=1 uv run pytest tests/live -s

Clones a public demo repo, runs its tests (green on the old version), edits a file so a test
fails, reruns, then kills the sandbox behind the backend's back and checks the next call recreates
it with the edit replayed. Sessions are recorded in the local test database.
"""

import os
import subprocess
import sys
import time
from pathlib import Path

import pytest

from warden.config import get_settings
from warden.db import sandbox as db
from warden.integrations.e2b_sandbox import E2BProvider
from warden.tools.sandbox import RepoSpec, SandboxBackend
from warden.tools.specs import parse_args

pytestmark = [
    pytest.mark.sandbox_live,
    pytest.mark.skipif(os.environ.get("WARDEN_LIVE_E2B") != "1", reason="set WARDEN_LIVE_E2B=1"),
]
API_DIR = Path(__file__).resolve().parents[2]
REPO_URL = os.environ.get(
    "WARDEN_LIVE_E2B_REPO", "https://github.com/adityaxxz/warden-demo-zod.git"
)
SIGNUP = "src/schemas/signup.ts"


def test_clone_run_edit_rerun_and_recreate() -> None:
    subprocess.run(
        [sys.executable, "-m", "alembic", "upgrade", "head"],
        cwd=API_DIR,
        check=True,
        capture_output=True,
    )
    settings = get_settings()
    assert settings.e2b_api_key, "E2B_API_KEY missing from .env"
    provider = E2BProvider(settings.e2b_api_key, settings.sandbox_template)
    job_id = f"live-e2b-{time.time_ns()}"
    backend = SandboxBackend(job_id, RepoSpec(REPO_URL, "main", "main"), provider)

    def call(tool: str, **args: object) -> str:
        r = backend.execute(tool, parse_args(tool, args), None)
        shown = "(edit)" if tool == "write_file" else args
        print(f"\n--- {tool} {shown} ok={r.ok}\n{r.output[-600:]}")
        return r.output

    try:
        started = time.monotonic()
        first = call("run_tests")
        print(f"[first run incl. clone + npm ci: {time.monotonic() - started:.1f} s]")
        assert first.startswith("PASSED"), first

        original = call("read_file", path=SIGNUP)
        assert "Name is required" in original
        call("write_file", path=SIGNUP, content=original.replace("Name is required", "Name?"))
        started = time.monotonic()
        second = call("run_tests")
        print(f"[second run, deps cached: {time.monotonic() - started:.1f} s]")
        assert second.startswith("FAILED"), second

        session = db.active_session(job_id)
        assert session is not None
        provider.connect(session.sandbox_id, timeout_s=60).kill()  # simulate expiry
        replayed = call("read_file", path=SIGNUP)
        assert "Name?" in replayed and "Name is required" not in replayed
        assert db.sandbox_usage(settings, job_id).sessions == 2
    finally:
        backend.close()
    usage = db.sandbox_usage(settings, job_id)
    print(f"\n[usage: {usage.sessions} sessions, {usage.seconds} s, ${usage.cost_usd}]")
    assert db.active_session(job_id) is None
