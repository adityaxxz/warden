"""Audit writer round-trip against local Postgres (skips if unreachable)."""

import subprocess
import sys
import uuid
from pathlib import Path

import pytest

from warden.observability.audit import args_hash, list_audit, write_audit

pytestmark = pytest.mark.integration

API_DIR = Path(__file__).resolve().parents[2]


@pytest.fixture(scope="module", autouse=True)
def migrated() -> None:
    proc = subprocess.run(
        [sys.executable, "-m", "alembic", "upgrade", "head"],
        cwd=API_DIR,
        capture_output=True,
        text=True,
        check=False,
    )
    if proc.returncode != 0:
        pytest.skip(f"Postgres not reachable or migration failed: {proc.stderr[-500:]}")


def test_rows_are_appended_in_order_with_hashed_args() -> None:
    job_id = f"test-{uuid.uuid4()}"
    write_audit(job_id=job_id, step=1, actor="agent", action="read_file", args={"path": "a.ts"})
    write_audit(
        job_id=job_id,
        step=2,
        actor="agent",
        action="git_push",
        args={"branch": "main"},
        decision="deny",
        rule_id="deny-push-main",
        result="denied",
    )

    rows = list_audit(job_id)
    assert [r.action for r in rows] == ["read_file", "git_push"]
    assert rows[1].decision == "deny"
    assert rows[1].rule_id == "deny-push-main"
    assert rows[1].args_hash == args_hash({"branch": "main"})
    assert rows[0].ts is not None
