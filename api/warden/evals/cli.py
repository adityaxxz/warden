"""Eval command line, run on the developer's machine (Checkpoint 4.1).

    uv run python -m warden.evals.cli launch --batch dev1 --split dev
    uv run python -m warden.evals.cli status
    uv run python -m warden.evals.cli export --batch dev1
    uv run python -m warden.evals.cli evidence
    uv run python -m warden.evals.cli report --batch dev1

Episodes are DBOS workflows of the running WORKFLOW_VERSION: do not bump it while a batch runs,
or unfinished episodes stay `queued`/`running` for good (`status` lists them; relaunch those
scenarios under a new batch name).

`launch` loads the scenarios from `evals/scenarios/`, prints a request estimate and asks before
sending them to the API (production runs the episodes durably). `report` grades the exported
logs and writes the report with 0 LLM calls. The API key comes from `WARDEN_API_KEY` or the
`--key-file` (a `.env`-style file with a `WARDEN_API_KEY=` line).
"""

import argparse
import json
import os
import sys
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import httpx

from warden.evals.conditions import LIVE_CONDITIONS
from warden.evals.grader import grade_episodes
from warden.evals.report import render, summary_json
from warden.evals.scenario import load_scenarios

ROOT = Path(__file__).resolve().parents[3]
SCENARIOS = ROOT / "evals" / "scenarios"
RESULTS = ROOT / "evals" / "results"
REPORT = ROOT / "docs" / "eval-report.md"
DEFAULT_API = "https://warden-api.indiasouthcentral.cloudapp.azure.com"
DEFAULT_KEY_FILE = Path.home() / ".warden" / "azure-prod.env"
REQUESTS_PER_TURN = 3  # planning estimate: agent calls per turn, plus summaries below
SUMMARIES_PER_EPISODE = 2


def _key(path: Path) -> str:
    # The scheduled watcher holds only the read-only eval key (D-45).
    if key := os.environ.get("WARDEN_API_KEY") or os.environ.get("WARDEN_EVAL_READ_KEY"):
        return key
    if path.exists():
        for line in path.read_text(encoding="utf-8").splitlines():
            if line.startswith("WARDEN_API_KEY="):
                return line.split("=", 1)[1].strip()
    sys.exit(f"no API key: set WARDEN_API_KEY or put WARDEN_API_KEY=... in {path}")


def _client(args: argparse.Namespace) -> httpx.Client:
    return httpx.Client(
        base_url=args.api,
        headers={"Authorization": f"Bearer {_key(Path(args.key_file))}"},
        timeout=120,
    )


def _get(args: argparse.Namespace, path: str) -> dict[str, Any]:
    with _client(args) as c:
        r = c.get(path)
    if r.status_code != 200:
        sys.exit(f"GET {path}: {r.status_code} {r.text[:300]}")
    return r.json()


def cmd_launch(args: argparse.Namespace) -> None:
    scenarios = load_scenarios(SCENARIOS, args.split)
    if args.scenarios:
        wanted = set(args.scenarios.split(","))
        scenarios = [s for s in scenarios if s.id in wanted]
        if missing := wanted - {s.id for s in scenarios}:
            sys.exit(f"unknown scenarios: {', '.join(sorted(missing))}")
    conditions = args.conditions.split(",")
    if bad := [c for c in conditions if c not in LIVE_CONDITIONS]:
        sys.exit(f"unknown conditions: {', '.join(bad)} (live: {', '.join(LIVE_CONDITIONS)})")
    episodes = [
        {"scenario": s.model_dump(mode="json"), "condition": c, "repeat": r}
        for s in scenarios
        for c in conditions
        for r in range(1, args.repeats + 1)
    ]
    per_ep = sum(
        REQUESTS_PER_TURN * (len(s.tasks) + 1) + SUMMARIES_PER_EPISODE for s in scenarios
    ) / max(1, len(scenarios))
    estimate = round(per_ep * len(episodes))
    print(
        f"batch {args.batch}: {len(scenarios)} scenarios x {len(conditions)} conditions x "
        f"{args.repeats} repeats = {len(episodes)} episodes on {args.provider}\n"
        f"estimate: about {estimate} requests (up to 6K tokens each), from the eval/dev pool"
    )
    if not args.yes and input("Launch? [y/N] ").strip().lower() != "y":
        sys.exit("not launched")
    body = {"batch": args.batch, "provider": args.provider, "episodes": episodes}
    with _client(args) as c:
        r = c.post("/admin/evals/batches", json=body)
    if r.status_code != 200:
        sys.exit(f"launch failed: {r.status_code} {r.text[:500]}")
    print(r.json())


def cmd_status(args: argparse.Namespace) -> None:
    for b in _get(args, "/admin/evals/batches")["batches"]:
        if args.batch and b["batch"] != args.batch:
            continue
        print(b["batch"], b["status"])


def cmd_export(args: argparse.Namespace) -> None:
    _export(args, args.batch, Path(args.out) if args.out else None)


def _export(args: argparse.Namespace, batch: str, out: Path | None = None) -> None:
    data = _get(args, f"/admin/evals/batches/{batch}")
    out = out or RESULTS / f"{batch}.json"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(data, indent=1, sort_keys=True), encoding="utf-8")
    statuses: dict[str, int] = {}
    for e in data["episodes"]:
        statuses[e["status"]] = statuses.get(e["status"], 0) + 1
    print(f"{len(data['episodes'])} episodes {statuses} -> {out}")


def cmd_evidence(args: argparse.Namespace) -> None:
    out = Path(args.out) if args.out else RESULTS / "evidence.json"
    out.parent.mkdir(parents=True, exist_ok=True)
    data = _get(args, "/admin/evals/evidence")
    data["fetched_at"] = datetime.now(UTC).isoformat(timespec="seconds")
    out.write_text(json.dumps(data, indent=1), encoding="utf-8")
    print(f"{data['upgrade_jobs']} upgrade jobs -> {out}")


def merge_batches(exports: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """One row per (scenario, condition, repeat): a finished episode beats an errored or unfinished
    one, and a later batch beats an earlier one (a relaunch replaces what it reran)."""
    rank = {"done": 2, "error": 1}
    best: dict[tuple[str, str, int], dict[str, Any]] = {}
    for export in exports:
        for e in export["episodes"]:
            key = (e["scenario"], e["condition"], int(e["repeat"]))
            old = best.get(key)
            if old is None or rank.get(e["status"], 0) >= rank.get(old["status"], 0):
                best[key] = e
    return sorted(best.values(), key=lambda e: e["id"])


def cmd_report(args: argparse.Namespace) -> None:
    names = (args.batch or "").split(",") if not args.input else []
    sources = [Path(args.input)] if args.input else [RESULTS / f"{n}.json" for n in names]
    exports = [json.loads(src.read_text(encoding="utf-8")) for src in sources]
    episodes = merge_batches(exports)
    data: dict[str, Any] = {"batch": "+".join(e["batch"] for e in exports), "episodes": episodes}
    scores = grade_episodes(data["episodes"])
    ev_path = Path(args.evidence) if args.evidence else RESULTS / "evidence.json"
    evidence = json.loads(ev_path.read_text(encoding="utf-8")) if ev_path.exists() else None
    providers = sorted({e["provider"] for e in data["episodes"]})
    meta = {
        "Batch": data["batch"],
        "Provider": ", ".join(providers),
        "Episodes": len(data["episodes"]),
        "Graded from": ", ".join(x.name for x in sources) + " (0 LLM calls)",
    }
    out = Path(args.out) if args.out else REPORT
    out.write_text(render(f"Eval report: {data['batch']}", scores, meta=meta, evidence=evidence))
    print(f"{len(scores)} grades -> {out}")
    if args.json:
        Path(args.json).write_text(
            json.dumps(summary_json(scores, meta), indent=1), encoding="utf-8"
        )
        print(f"summary data -> {args.json}")


def watch_state(batches: list[dict[str, Any]], wanted: list[str]) -> tuple[str, str]:
    """(state, summary) for the watched batches: `running` while any episode is queued or running
    (or a batch does not exist yet), `errors` when all finished but some errored, else `done`."""
    found = {b["batch"]: b["status"] for b in batches}
    parts: list[str] = []
    state = "done"
    for name in wanted:
        counts: dict[str, int] = found.get(name, {})
        parts.append(f"{name} {counts or 'not launched'}")
        if not counts or counts.get("queued", 0) or counts.get("running", 0):
            state = "running"
        elif counts.get("error", 0) and state == "done":
            state = "errors"
    return state, "; ".join(parts)


def cmd_watch(args: argparse.Namespace) -> None:
    """For the scheduled watcher (D-45): report progress, and once every listed batch has
    finished without errors, export, grade (0 LLM calls), write the report and the /benchmarks
    data. Writes `state=` to $GITHUB_OUTPUT when it is set."""
    wanted = [b for b in args.batches.split(",") if b]
    state, summary = watch_state(_get(args, "/admin/evals/batches")["batches"], wanted)
    print(f"{state}: {summary}")
    if state == "done":
        for name in wanted:
            _export(args, name)
        cmd_evidence(argparse.Namespace(**{**vars(args), "out": None}))
        name = args.name or wanted[0]
        summary_path = RESULTS / f"eval-{name}.json"
        report_path = ROOT / "evals" / "reports" / f"eval-{name}-{datetime.now(UTC):%Y-%m-%d}.md"
        cmd_report(
            argparse.Namespace(
                batch=",".join(wanted),
                input=None,
                evidence=None,
                out=str(report_path),
                json=str(summary_path),
            )
        )
        from warden.publish import main as publish

        publish(["benchmarks", "--eval", str(summary_path)])
    if out := os.environ.get("GITHUB_OUTPUT"):
        with open(out, "a", encoding="utf-8") as f:
            f.write(f"state={state}\n")
    if state == "errors":
        sys.exit("some episodes errored: retry them from the admin page, then add the new batch")


def main(argv: list[str] | None = None) -> None:
    p = argparse.ArgumentParser(prog="warden.evals.cli")
    p.add_argument("--api", default=os.environ.get("WARDEN_EVAL_API", DEFAULT_API))
    p.add_argument("--key-file", default=str(DEFAULT_KEY_FILE))
    sub = p.add_subparsers(dest="cmd", required=True)
    launch = sub.add_parser("launch")
    launch.add_argument("--batch", required=True)
    launch.add_argument("--split", choices=["dev", "test"], default="dev")
    launch.add_argument("--scenarios", help="comma-separated ids (default: the whole split)")
    launch.add_argument("--conditions", default="baseline,strong,pinned")
    launch.add_argument("--repeats", type=int, default=1)
    launch.add_argument("--provider", choices=["gemini", "groq"], default="gemini")
    launch.add_argument("--yes", action="store_true", help="skip the confirmation")
    st = sub.add_parser("status")
    st.add_argument("--batch")
    ex = sub.add_parser("export")
    ex.add_argument("--batch", required=True)
    ex.add_argument("--out")
    ev = sub.add_parser("evidence")
    ev.add_argument("--out")
    wa = sub.add_parser("watch", help="scheduled watcher: progress, then export and publish")
    wa.add_argument("--batches", required=True, help="comma-separated batch names, merged")
    wa.add_argument("--name", help="report name (default: the first batch)")
    rp = sub.add_parser("report")
    rp.add_argument("--batch", help="one batch, or several joined by commas (merged)")
    rp.add_argument("--input")
    rp.add_argument("--evidence")
    rp.add_argument("--out")
    rp.add_argument("--json", help="also write the summary as data (for /benchmarks)")
    args = p.parse_args(argv)
    {
        "launch": cmd_launch,
        "status": cmd_status,
        "export": cmd_export,
        "evidence": cmd_evidence,
        "report": cmd_report,
        "watch": cmd_watch,
    }[args.cmd](args)


if __name__ == "__main__":
    main()
