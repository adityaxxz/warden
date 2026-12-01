"""VM variant of the chaos test (D-17): survive `sudo reboot` instead of a process kill.

Runs on the production VM with the production image, the `tests/` folder mounted, and its own
database (`warden_chaos`, same Azure server) so no test rows land in production tables. Steps are
in docs/runbook.md ("Chaos test on the VM"). Commands:

    python -m tests.chaos.vm seed --jobs 10 --store /data/chaos.sqlite
    python -m tests.chaos.vm worker --store /data/chaos.sqlite   # container, restarts on boot
    python -m tests.chaos.vm progress --store /data/chaos.sqlite
    python -m tests.chaos.vm verify --store /data/chaos.sqlite --report /data/chaos-vm.md

After the reboot Docker restarts the worker; DBOS recovers the unfinished jobs. Starting a job ID
again is a no-op in DBOS, so the worker can always pass every seeded ID.
"""

import argparse
import sqlite3
import sys
import time
import uuid
from collections import Counter
from pathlib import Path

from tests.chaos.scenario import SIDE_EFFECT_TOOLS, TOOL_CALLS, new_repo
from tests.chaos.store import ChaosStore

TERMINAL = {"succeeded", "failed", "blocked", "budget_exhausted"}


def _job_ids(store: Path) -> list[str]:
    conn = sqlite3.connect(store)
    try:
        return [r[0] for r in conn.execute("SELECT job_id FROM repos ORDER BY job_id")]
    finally:
        conn.close()


def seed(store_path: Path, jobs: int) -> None:
    store = ChaosStore(store_path)
    run_id = uuid.uuid4().hex[:8]
    for i in range(jobs):
        store.seed(f"chaos-vm-{run_id}-{i:03d}", new_repo(), crash_after_effect=None)
    print(f"seeded {jobs} jobs (run {run_id}) in {store_path}")


def worker(store_path: Path) -> None:
    from tests.chaos import worker as chaos_worker

    argv = ["--store", str(store_path)]
    for job_id in _job_ids(store_path):
        argv += ["--start", job_id]
    sys.argv = ["tests.chaos.worker", *argv]
    chaos_worker.main()


def _summary(store_path: Path) -> tuple[list[str], dict[str, str]]:
    from warden.db.jobs import get_job

    ids = _job_ids(store_path)
    statuses: dict[str, str] = {}
    for job_id in ids:
        job = get_job(job_id)
        statuses[job_id] = job.status if job else "not started"
    return ids, statuses


def progress(store_path: Path) -> None:
    ids, statuses = _summary(store_path)
    print(dict(Counter(statuses.values())), f"of {len(ids)} jobs")


def verify(store_path: Path, report: Path | None, wait_s: int) -> None:
    from warden.observability.audit import list_audit

    deadline = time.monotonic() + wait_s
    ids, statuses = _summary(store_path)
    while time.monotonic() < deadline and not all(s in TERMINAL for s in statuses.values()):
        time.sleep(5)
        ids, statuses = _summary(store_path)
    store = ChaosStore(store_path)
    rows: list[str] = []
    dup_effects = dup_audit = ok = 0
    for job_id in ids:
        repo = store.load(job_id)
        effects = Counter(c.tool for c in repo.effects)
        audit = list_audit(job_id)
        keys = Counter(r.call_key for r in audit)
        d_eff = sum(n - 1 for n in effects.values() if n > 1)
        d_aud = sum(n - 1 for n in keys.values() if n > 1)
        good = (
            statuses[job_id] == "succeeded"
            and d_eff == 0
            and d_aud == 0
            and all(effects[t] == 1 for t in SIDE_EFFECT_TOOLS)
            and len(audit) == TOOL_CALLS
        )
        dup_effects, dup_audit, ok = dup_effects + d_eff, dup_audit + d_aud, ok + good
        rows.append(
            f"| {job_id} | {statuses[job_id]} | {effects['git_push']} / {effects['open_pr']} / "
            f"{effects['post_comment']} | {len(audit)} | {'ok' if good else 'FAIL'} |"
        )
    text = "\n".join(
        [
            "# Chaos run on the VM (reboot)",
            "",
            f"Jobs: {len(ids)}. Passing every check: **{ok}/{len(ids)}**. "
            f"Duplicate side effects: **{dup_effects}**. Duplicate audit rows: **{dup_audit}**.",
            "",
            "| Job | Status | Push / PR / Comment | Audit rows | Check |",
            "|---|---|---|---|---|",
            *rows,
            "",
        ]
    )
    if report:
        report.write_text(text, encoding="utf-8")
    print(text)
    sys.exit(0 if ok == len(ids) else 1)


def main() -> None:
    parser = argparse.ArgumentParser()
    sub = parser.add_subparsers(dest="cmd", required=True)
    for name in ("seed", "worker", "progress", "verify"):
        p = sub.add_parser(name)
        p.add_argument("--store", type=Path, required=True)
        if name == "seed":
            p.add_argument("--jobs", type=int, default=10)
        if name == "verify":
            p.add_argument("--report", type=Path)
            p.add_argument("--wait", type=int, default=300)
    args = parser.parse_args()
    if args.cmd == "seed":
        seed(args.store, args.jobs)
    elif args.cmd == "worker":
        worker(args.store)
    elif args.cmd == "progress":
        progress(args.store)
    else:
        verify(args.store, args.report, args.wait)


if __name__ == "__main__":
    main()
