# Warden

An open-source, durable, policy-enforced runtime for long-running AI agents, shipped with an
upgrade agent that fixes breaking changes in Renovate major-version PRs on npm/TypeScript repos.

> Status: Phase 2 of 5 done (governed agent core, tested with fake tools). Next: real GitHub,
> Renovate and sandbox integration. Architecture: [docs/architecture.md](docs/architecture.md).

## Why
_TBD (end of Phase 1)._ Rules given early to long-running agents get lost after context
compaction, in-flight work is lost on restarts, and retried agents can act twice.

## How it works
The LLM only proposes tool calls. Warden decides, executes, records, and never runs a side effect
twice. Full write-up at the end of Phase 3; diagrams in [docs/architecture.md](docs/architecture.md).
- **Durable jobs** (DBOS on Postgres): every LLM call and tool call is a checkpointed step; a crash,
  deploy or VM reboot mid-job resumes where it stopped. Side-effecting tools carry an idempotency
  key, which covers the gap between an effect and its checkpoint.
- **Policy gate:** `.warden/policy.yaml` with `deny`, `ask` and `allow` rules on tool, branch, path
  globs, bump type and files changed. Deterministic code, not a prompt; read from the default branch
  once per job; every decision and its rule land in the audit log.
- **Context manager:** `pinned` mode keeps the rules in the never-compacted system message plus a
  task-state block, and logs per compaction whether each rule survived (baselines: `none`, and
  `summarize` with an unedited off-the-shelf summarizer).
- **Free-tier LLM layer:** Gemini 3.5 Flash-Lite (primary) and Groq gpt-oss-120b behind one
  interface. A Postgres budget ledger enforces per-minute and per-day limits plus daily
  reservations (demo vs eval), so evals can never eat the live demo's quota. When quota runs out,
  the job durably sleeps until the reset instead of failing. Every real response is recorded to a
  cassette. `GET /budget` shows today's usage.

## Results
- **Chaos test:** 50 agent jobs, each with one worker crash (25 random SIGKILLs, 25 crashes inside
  the window between a side effect and its checkpoint): **50/50 completed, 0 duplicate side effects,
  0 duplicate audit rows**; all 25 re-run side-effect steps were absorbed by the idempotency key;
  median recovery 5.5 s. A negative control (keys ignored) does produce duplicates, so the zero is a
  real measurement. [Report](evals/reports/chaos-2026-12-02.md).
- **Reboot test on the production VM:** 10 jobs mid-run, `sudo reboot`; Docker restarted the
  containers 25 s later, DBOS recovered every job: **10/10 completed, 0 duplicates**, the remaining
  PRs and comments happened once, after boot. [Report](evals/reports/chaos-vm-2026-12-02.md).
- Eval of post-compaction policy violations: Phase 4.

## Run locally
Prerequisites: [uv](https://docs.astral.sh/uv/), Docker, Node 20+.

```bash
docker compose up -d          # local Postgres
cd api
uv sync                       # installs Python 3.12 deps
uv run alembic upgrade head   # create Warden tables
uv run ruff check && uv run pyright && uv run pytest
uv run uvicorn warden.main:app --reload
```

Try it: `curl -X POST localhost:8000/jobs -H 'content-type: application/json' -d '{"kind":"hello"}'`,
then `curl localhost:8000/jobs/<job_id>` to see status and step history. (Locally the API is open;
in production every route except `/health` needs `Authorization: Bearer $WARDEN_API_KEY`.)

Chaos test: `uv run pytest -m chaos` (5 jobs), or
`uv run python -m tests.chaos.harness --jobs 50 --report ../evals/reports/chaos-<date>.md`.

## Deploy
`main` deploys automatically after CI passes: GitHub Actions builds the API image, pushes it to GHCR, and deploys it over SSH to one always-on Azure VM (Docker Compose with Caddy for HTTPS, Azure Database for PostgreSQL). The deploy key can only run the deploy script. See `deploy/` and [docs/runbook.md](docs/runbook.md).

## Repo layout
- `api/`: Python backend (FastAPI + DBOS)
- `dashboard/`: Next.js dashboard
- `evals/`: eval scenarios, conditions, runner, reports
- `demo-repos/`: demo TypeScript repos with planted breaking changes
- `docs/architecture.md`: components, one agent turn, durability and policy design

## Related work
_TBD (Phase 4)._

## License
MIT
