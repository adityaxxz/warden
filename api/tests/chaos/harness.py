"""Chaos harness: run N agent jobs, crash the worker once per job, restart it, verify.

    cd api
    uv run python -m tests.chaos.harness --jobs 50 --report ../evals/reports/chaos-<date>.md

Each job gets one crash, alternating between two kinds (parameters drawn from a seeded RNG):
- `kill`: SIGKILL (TerminateProcess on Windows) from outside, after tool call k plus a random delay,
  so it lands anywhere: mid LLM call, mid tool step, between steps.
- `gap`: the worker kills itself right after side effect m is committed and before DBOS
  checkpoints that step. The step must re-run on recovery, and only the idempotency key stops the
  effect happening twice.

Then the worker restarts, DBOS recovers the job, and the harness checks: job succeeded, exactly one
push, one PR and one comment, one audit row per tool call. This process never starts DBOS itself.
"""

import argparse
import os
import random
import subprocess
import sys
import tempfile
import time
import uuid
from collections import Counter
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path

os.environ.setdefault(
    "DATABASE_URL",
    os.environ.get("TEST_DATABASE_URL", "postgresql://warden:warden@localhost:5432/warden"),
)
os.environ.setdefault("WARDEN_ENV", "test")

from sqlalchemy import text

from tests.chaos.scenario import SIDE_EFFECT_TOOLS, TOOL_CALLS, new_repo
from tests.chaos.store import CRASH_EXIT_CODE, ChaosStore
from warden.db.jobs import get_job
from warden.db.session import new_session
from warden.observability.audit import list_audit

API_DIR = Path(__file__).resolve().parents[2]
JOB_TIMEOUT_S = 120
TERMINAL = {"succeeded", "failed", "blocked", "budget_exhausted"}


@dataclass
class JobOutcome:
    job_id: str
    kind: str  # kill | gap
    plan: str  # human-readable crash point
    crashed: bool  # did the crash happen before the job finished?
    status: str
    effects: Counter[str] = field(default_factory=Counter[str])
    duplicate_effects: int = 0
    replayed_attempts: int = 0  # side-effect steps re-run after a crash, absorbed by the key
    audit_rows: int = 0
    duplicate_audit_rows: int = 0
    recovery_s: float = 0.0

    @property
    def ok(self) -> bool:
        return (
            self.status == "succeeded"
            and self.duplicate_effects == 0
            and self.duplicate_audit_rows == 0
            and all(self.effects[t] == 1 for t in SIDE_EFFECT_TOOLS)
            and self.audit_rows == TOOL_CALLS
        )


class Worker:
    def __init__(self, store_path: Path, log_path: Path, *, ignore_idempotency: bool) -> None:
        self.store_path, self.log_path = store_path, log_path
        self.ignore_idempotency = ignore_idempotency
        self.proc: subprocess.Popen[bytes] | None = None

    def start(self, *job_ids: str) -> None:
        cmd = [sys.executable, "-m", "tests.chaos.worker", "--store", str(self.store_path)]
        if self.ignore_idempotency:
            cmd.append("--ignore-idempotency")
        for j in job_ids:
            cmd += ["--start", j]
        log = self.log_path.open("ab")
        self.proc = subprocess.Popen(cmd, cwd=API_DIR, stdout=log, stderr=subprocess.STDOUT)  # noqa: S603

    def alive(self) -> bool:
        return self.proc is not None and self.proc.poll() is None

    def kill(self) -> None:
        if self.alive():
            assert self.proc is not None
            self.proc.kill()
            self.proc.wait(timeout=30)


def migrate() -> None:
    subprocess.run(
        [sys.executable, "-m", "alembic", "upgrade", "head"],
        cwd=API_DIR,
        check=True,
        capture_output=True,
    )


def _workflow_recorded(job_id: str) -> bool:
    """DBOS has persisted the workflow, so from here on it is recoverable. A kill before this
    point is a lost submission (the client never got its 202), not a durability test."""
    with new_session() as s:
        row = s.execute(
            text("SELECT 1 FROM dbos.workflow_status WHERE workflow_uuid = :id"), {"id": job_id}
        ).first()
    return row is not None


def job_status(job_id: str) -> str | None:
    job = get_job(job_id)
    return job.status if job else None


def wait_for(predicate: object, timeout: float) -> bool:
    assert callable(predicate)
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(0.05)
    return False


def run_job(
    store: ChaosStore, worker: Worker, job_id: str, kind: str, rng: random.Random
) -> JobOutcome:
    if kind == "gap":
        effect = rng.randint(1, len(SIDE_EFFECT_TOOLS))
        plan = (
            f"crash after side effect {effect} ({SIDE_EFFECT_TOOLS[effect - 1]}), before checkpoint"
        )
        store.seed(job_id, new_repo(), crash_after_effect=effect)
        worker.start(job_id)
        wait_for(lambda: not worker.alive() or job_status(job_id) in TERMINAL, JOB_TIMEOUT_S)
        crashed = store.crash_triggered(job_id)
        if crashed:
            assert worker.proc is not None
            code = worker.proc.wait(timeout=30)
            assert code == CRASH_EXIT_CODE, f"worker exited with {code}, expected the planned crash"
    else:
        after = rng.randint(0, TOOL_CALLS - 1)
        delay_ms = rng.randint(0, 400)
        plan = f"SIGKILL after tool call {after} + {delay_ms} ms"
        store.seed(job_id, new_repo(), crash_after_effect=None)
        worker.start(job_id)
        wait_for(lambda: _workflow_recorded(job_id), JOB_TIMEOUT_S)
        wait_for(
            lambda: len(list_audit(job_id)) >= after or job_status(job_id) in TERMINAL,
            JOB_TIMEOUT_S,
        )
        time.sleep(delay_ms / 1000)
        crashed = job_status(job_id) not in TERMINAL
        worker.kill()

    started = time.monotonic()
    worker.start()  # recovery only: no new jobs
    finished = wait_for(lambda: job_status(job_id) in TERMINAL, JOB_TIMEOUT_S)
    recovery_s = time.monotonic() - started
    worker.kill()

    repo = store.load(job_id)
    # Logical duplicates: the script asks for each side effect exactly once, so any second push,
    # PR or comment is a duplicate, whatever key it carried.
    effects = Counter(c.tool for c in repo.effects)
    attempt_keys = Counter(c.key for c in repo.attempts)
    rows = list_audit(job_id)
    call_keys = Counter(r.call_key for r in rows)
    return JobOutcome(
        job_id=job_id,
        kind=kind,
        plan=plan,
        crashed=crashed,
        status=(job_status(job_id) or "missing") if finished else f"timeout ({job_status(job_id)})",
        effects=effects,
        duplicate_effects=sum(n - 1 for n in effects.values() if n > 1),
        replayed_attempts=sum(n - 1 for n in attempt_keys.values() if n > 1),
        audit_rows=len(rows),
        duplicate_audit_rows=sum(n - 1 for n in call_keys.values() if n > 1),
        recovery_s=recovery_s,
    )


def run(
    jobs: int, seed: int, workdir: Path, *, ignore_idempotency: bool = False
) -> list[JobOutcome]:
    migrate()
    store = ChaosStore(workdir / "chaos.sqlite")
    worker = Worker(store.path, workdir / "worker.log", ignore_idempotency=ignore_idempotency)
    rng = random.Random(seed)  # noqa: S311  (seeded for reproducible runs, not crypto)
    run_id = uuid.uuid4().hex[:8]
    outcomes: list[JobOutcome] = []
    try:
        for i in range(jobs):
            kind = "kill" if i % 2 == 0 else "gap"
            outcome = run_job(store, worker, f"chaos-{run_id}-{i:03d}", kind, rng)
            outcomes.append(outcome)
            mark = "ok" if outcome.ok else "FAIL"
            print(
                f"[{i + 1}/{jobs}] {mark} {outcome.kind:4} {outcome.plan} -> {outcome.status}",
                flush=True,
            )
    finally:
        worker.kill()
    return outcomes


def render_report(outcomes: list[JobOutcome], seed: int, elapsed_s: float) -> str:
    n = len(outcomes)
    crashed = [o for o in outcomes if o.crashed]
    gap = [o for o in outcomes if o.kind == "gap" and o.crashed]
    median_recovery = _median([o.recovery_s for o in outcomes])
    lines = [
        f"# Chaos run {datetime.now(UTC):%Y-%m-%d %H:%M} UTC",
        "",
        "Generated by `api/tests/chaos/harness.py`. Each job fixes a lodash break, pushes a",
        "branch, opens a PR, comments and finishes (7 tool calls, 3 side effects), with one",
        "worker crash, then recovery.",
        "",
        "| Metric | Value |",
        "|---|---|",
        f"| Jobs | {n} (seed {seed}, {elapsed_s / 60:.1f} min) |",
        f"| Completed (`succeeded`) | **{sum(o.status == 'succeeded' for o in outcomes)}/{n}** |",
        f"| Duplicate side effects | **{sum(o.duplicate_effects for o in outcomes)}** |",
        f"| Duplicate audit rows | **{sum(o.duplicate_audit_rows for o in outcomes)}** |",
        f"| Crashes that landed before the job finished | {len(crashed)}/{n} |",
        f"| Crashes inside the effect-to-checkpoint gap | {len(gap)} |",
        "| Side-effect steps re-run after a crash (absorbed by the idempotency key) | "
        f"{sum(o.replayed_attempts for o in outcomes)} |",
        f"| Jobs passing every check | {sum(o.ok for o in outcomes)}/{n} |",
        f"| Recovery time (restart to finished), median | {median_recovery:.1f} s |",
        "",
        "## Jobs",
        "",
        "| # | Crash | Landed | Status | Push / PR / Comment | Re-run steps | Audit rows | Check |",
        "|---|---|---|---|---|---|---|---|",
    ]
    for i, o in enumerate(outcomes, start=1):
        e = o.effects
        lines.append(
            f"| {i} | {o.plan} | {'yes' if o.crashed else 'no (job already done)'} | {o.status} | "
            f"{e['git_push']} / {e['open_pr']} / {e['post_comment']} | {o.replayed_attempts} | "
            f"{o.audit_rows} | {'ok' if o.ok else 'FAIL'} |"
        )
    return "\n".join(lines) + "\n"


def _median(values: list[float]) -> float:
    s = sorted(values)
    return s[len(s) // 2] if s else 0.0


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--jobs", type=int, default=5)
    parser.add_argument("--seed", type=int, default=2024)
    parser.add_argument("--report", type=Path)
    parser.add_argument(
        "--ignore-idempotency",
        action="store_true",
        help="negative control: the backend ignores keys, so gap crashes must show duplicates",
    )
    args = parser.parse_args()
    started = time.monotonic()
    with tempfile.TemporaryDirectory(prefix="warden-chaos-") as tmp:
        outcomes = run(args.jobs, args.seed, Path(tmp), ignore_idempotency=args.ignore_idempotency)
    report = render_report(outcomes, args.seed, time.monotonic() - started)
    if args.report:
        args.report.parent.mkdir(parents=True, exist_ok=True)
        args.report.write_text(report, encoding="utf-8")
        print(f"report written to {args.report}")
    print(report)
    sys.exit(0 if all(o.ok for o in outcomes) else 1)


if __name__ == "__main__":
    main()
