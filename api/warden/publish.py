"""Publish static snapshots for the public dashboard pages (D-34), run on the developer's machine.

    uv run python -m warden.publish demo --job up-6906b9-warden-demo-lru-cache-3-2555d8966581

Fetches one job through the admin API (bearer key), keeps only the allowlisted fields and writes
`dashboard/lib/demo/job.json`, which the dashboard renders at `/demo` at build time. Review the
diff, then commit: no new public API route exists, and the page keeps working when the VM is down.
Only a job on a public repository is published (checked with GitHub's public API).
"""

import argparse
import json
import sys
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import httpx

from warden.evals.cli import DEFAULT_API, DEFAULT_KEY_FILE, ROOT, _get  # pyright: ignore[reportPrivateUsage]

DEMO_FILE = ROOT / "dashboard" / "lib" / "demo" / "job.json"
RESULT_CHARS = 1_500
PUBLIC_REPO_API = "https://api.github.com/repos/"

JOB_FIELDS = (
    "job_id",
    "kind",
    "status",
    "repo",
    "pr_number",
    "title",
    "packages",
    "created_at",
    "finished_at",
    "updated_at",
    "policy_hash",
    "renovate_pr_url",
    "delivered_pr_url",
)
AUDIT_FIELDS = ("step", "actor", "action", "decision", "rule_id", "result", "ts")
APPROVAL_FIELDS = (
    "tool",
    "rule_id",
    "reason",
    "summary",
    "status",
    "decided_by",
    "note",
    "created_at",
    "decided_at",
)
TOTAL_FIELDS = (
    "files_changed",
    "last_test_result",
    "llm_requests",
    "tokens",
    "steps",
    "sandbox_seconds",
    "sandbox_cost_usd",
    "model",
)


def _pick(d: dict[str, Any], keys: tuple[str, ...]) -> dict[str, Any]:
    return {k: d.get(k) for k in keys}


def clean_demo(job: dict[str, Any], diff: dict[str, Any]) -> dict[str, Any]:
    """The allowlisted view: what the public page needs, nothing else (no installation or account
    IDs, no approval request bodies, tool results cut)."""
    if job.get("status") in ("running", "queued", "waiting_approval", "pending"):
        raise ValueError("only a finished job can be published")
    out = _pick(job, JOB_FIELDS)
    out.update(
        error=None,
        queue_reason=None,
        queued_until=None,
        can_decide=False,
        steps=[],  # DBOS step names are internal detail; the timeline is the audit log
        audit=[
            {
                **_pick(a, AUDIT_FIELDS),
                "result": (a.get("result") or "")[:RESULT_CHARS] or None,
            }
            for a in job.get("audit", [])
        ],
        approvals=[
            {
                **_pick(a, APPROVAL_FIELDS),
                "call_key": "",
                "job_id": job["job_id"],
                "request": {},
                "expires_at": None,
                "repo": job.get("repo"),
                "pr_number": job.get("pr_number"),
                "can_decide": False,
            }
            for a in job.get("approvals", [])
        ],
        totals=_pick(job.get("totals", {}), TOTAL_FIELDS),
    )
    files = [
        {k: f.get(k) for k in ("path", "status", "diff", "truncated")}
        for f in diff.get("files", [])
    ]
    return {
        "job": out,
        "diff": {"files": files, "full_diff_url": diff.get("full_diff_url")},
        "exported_at": datetime.now(UTC).isoformat(timespec="seconds"),
    }


def _is_public(repo: str) -> bool:
    r = httpx.get(PUBLIC_REPO_API + repo, timeout=20, headers={"User-Agent": "warden-publish"})
    return r.status_code == 200 and r.json().get("private") is False


def cmd_demo(args: argparse.Namespace) -> None:
    job = _get(args, f"/jobs/{args.job}")
    repo = str(job.get("repo") or "")
    if not repo or not _is_public(repo):
        sys.exit(f"refused: {repo or 'the job'} is not a public repository")
    diff = _get(args, f"/jobs/{args.job}/diff")
    snapshot = clean_demo(job, diff)
    out = Path(args.out) if args.out else DEMO_FILE
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(snapshot, indent=1, ensure_ascii=False) + "\n", encoding="utf-8")
    print(f"{repo} job {args.job}: {len(snapshot['job']['audit'])} timeline rows -> {out}")
    print("Review the file, then commit it with the dashboard.")


BENCH_FILE = ROOT / "dashboard" / "lib" / "benchmarks.json"
RESULTS = ROOT / "evals" / "results"


def cmd_benchmarks(args: argparse.Namespace) -> None:
    """Combine the upgrade and chaos facts, the production evidence and (once it exists) the eval
    summary from `warden.evals.cli report --json` into the /benchmarks data file."""
    facts = json.loads((RESULTS / "facts.json").read_text(encoding="utf-8"))
    evidence = json.loads((RESULTS / "evidence.json").read_text(encoding="utf-8"))
    rule_eval = json.loads(Path(args.eval).read_text(encoding="utf-8")) if args.eval else None
    if rule_eval is not None:
        # Published data never names the model or provider (developer rule, 2026-12-17).
        rule_eval.get("meta", {}).pop("Provider", None)
    data = {
        "upgrade": facts["upgrade"],
        "real_world": facts["real_world"],  # 4.2 upgrade-quality report, 2026-12-18
        "chaos": facts["chaos"],
        "production": evidence,
        "rule_eval": rule_eval,
        "exported_at": datetime.now(UTC).isoformat(timespec="seconds"),
    }
    out = Path(args.out) if args.out else BENCH_FILE
    out.write_text(json.dumps(data, indent=1, ensure_ascii=False) + "\n", encoding="utf-8")
    print(f"benchmarks ({'with' if rule_eval else 'without'} the rule eval) -> {out}")


def main(argv: list[str] | None = None) -> None:
    p = argparse.ArgumentParser(prog="warden.publish")
    p.add_argument("--api", default=DEFAULT_API)
    p.add_argument("--key-file", default=str(DEFAULT_KEY_FILE))
    sub = p.add_subparsers(dest="cmd", required=True)
    demo = sub.add_parser("demo")
    demo.add_argument("--job", required=True)
    demo.add_argument("--out")
    bench = sub.add_parser("benchmarks")
    bench.add_argument("--eval", help="summary JSON from `warden.evals.cli report --json`")
    bench.add_argument("--out")
    args = p.parse_args(argv)
    {"demo": cmd_demo, "benchmarks": cmd_benchmarks}[args.cmd](args)


if __name__ == "__main__":
    main()
