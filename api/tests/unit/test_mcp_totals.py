"""MCP replies never name the model or provider that ran a job."""

from warden.accounts.jobs import JobTotals
from warden.mcp.server import job_totals


def test_job_totals_never_name_the_model() -> None:
    totals = JobTotals(
        files_changed=["src/a.ts"],
        last_test_result="PASSED",
        llm_requests=3,
        tokens=900,
        steps=4,
        sandbox_seconds=12.0,
        sandbox_cost_usd=0.01,
        model="secret-model-name",
    )
    shown = job_totals(totals)
    assert shown["llm_requests"] == 3 and shown["files_changed"] == ["src/a.ts"]
    assert "model" not in shown and "secret-model-name" not in str(shown)
