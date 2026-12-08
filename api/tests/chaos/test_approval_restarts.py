"""3.6 acceptance: an approval survives two deploys, then a person approves and the job resumes.

A real worker process runs the scripted job; the policy asks before open_pr. While the job waits
for a person, the worker is killed and restarted twice (a deploy is exactly that: the process goes
away, a new one recovers its workflows from Postgres). Then the decision is made the way the API
makes it (the row first, then a DBOS message from another process), and the job opens the PR.

The wait's deadline is durable too: the approval row expires 24 hours after it opened, and DBOS
recorded the recv timeout at the first attempt, so a restart neither resets nor shortens it.
"""

import time
from collections import Counter
from datetime import timedelta
from pathlib import Path

import pytest
from dbos import DBOSClient

from tests.chaos.harness import TERMINAL, Worker, job_status, migrate, wait_for
from tests.chaos.scenario import ASK_POLICY, new_repo
from tests.chaos.store import ChaosStore
from warden.agent.loop import approval_topic
from warden.config import get_settings
from warden.db import approvals as approvals_db
from warden.observability.audit import list_audit

pytestmark = [pytest.mark.chaos, pytest.mark.integration]


def _pending(job_id: str) -> bool:
    return bool(approvals_db.pending(job_id))


def test_an_approval_survives_two_deploys_and_the_job_then_opens_the_pr(tmp_path: Path) -> None:
    migrate()
    store = ChaosStore(tmp_path / "chaos.sqlite")
    worker = Worker(store.path, tmp_path / "worker.log", ignore_idempotency=False)
    job_id = f"chaos-approval-{time.time_ns()}"
    store.seed(job_id, new_repo(ASK_POLICY), crash_after_effect=None)
    try:
        worker.start(job_id)
        assert wait_for(lambda: _pending(job_id), 60), "the job never asked for approval"
        row = approvals_db.pending(job_id)[0]
        assert (row.tool, row.rule_id, job_status(job_id)) == (
            "open_pr",
            "approve-pr",
            "waiting_approval",
        )
        assert row.expires_at is not None and row.created_at is not None
        assert row.expires_at - row.created_at == timedelta(
            seconds=get_settings().approval_timeout_s
        )
        assert "open_pr warden/lodash-pluck: 1 file changed (src/names.ts)" in row.summary

        for _deploy in range(2):
            worker.kill()
            worker.start()  # recovery only
            time.sleep(3)  # the new process takes the workflow back and waits again
            assert _pending(job_id) and job_status(job_id) == "waiting_approval"
            assert not [e for e in store.load(job_id).effects if e.tool == "open_pr"]

        decided = approvals_db.decide(job_id, "approved", by="dev", note="next day: looks right")
        assert decided is not None
        client = DBOSClient(system_database_url=get_settings().dbos_database_url)
        client.send(
            job_id,
            {"status": "approved"},
            approval_topic(decided.call_key),
            idempotency_key=f"approval:{decided.call_key}",
        )
        assert wait_for(lambda: job_status(job_id) in TERMINAL, 60), job_status(job_id)
    finally:
        worker.kill()

    assert job_status(job_id) == "succeeded"
    effects = Counter(e.tool for e in store.load(job_id).effects)
    assert effects == Counter({"git_push": 1, "open_pr": 1, "post_comment": 1})
    decisions = [(a.action, a.decision, a.rule_id) for a in list_audit(job_id)]
    assert ("open_pr", "ask", "approve-pr") in decisions
    assert ("approval", "allow", "approve-pr") in decisions
    assert ("open_pr", "allow", "approved:approve-pr") in decisions
