# Warden

An open-source, durable, policy-enforced runtime for long-running AI agents, shipped with an
upgrade agent that fixes breaking changes in Renovate major-version PRs on npm/TypeScript repos.

Live at [warden.adra.pw](https://warden.adra.pw) (beta). The LLM only proposes tool calls; Warden
decides, executes, records, and never runs a side effect twice.

> Status: Phases 1 to 3 of 5 done: governed agent core, real GitHub/Renovate/sandbox integration,
> the upgrade agent, and the multi-user product (GitHub sign-in, tenant isolation, approvals,
> dashboard, capacity limits). Next: evals of policy retention after context compaction, MCP
> access, launch. Architecture: [docs/architecture.md](docs/architecture.md).

## Why
Agents that run for a long time break in three ways. Rules given early get lost when the context is
compacted. Work in flight is lost when the process restarts. A retried agent can act twice: push
twice, open two PRs, post the same comment again. Warden is a runtime that removes all three, and
the upgrade agent is its first real workload.

## How it works

**The upgrade job, end to end:**
1. Renovate opens a major-version PR on a repo you enabled (say `zod` 3 to 4) and CI fails.
2. GitHub sends a signed webhook. Warden checks it is a Renovate major bump at the same commit and
   that the repo's owner may run jobs, then starts a durable job.
3. **Admission:** each person gets 1 job a day and 1 running at a time on a shared free model
   quota. A job over a limit waits in a queue (durably, across restarts) and starts after the
   reset; before starting it checks the PR has not moved on.
4. In an [E2B](https://e2b.dev) sandbox: the package's official codemod runs first, then a
   behaviour snapshot records what the old version did, and a work order maps every compiler error
   to the matching section of the official migration guide.
5. The agent loop (Gemini Flash-Lite) reads, edits and runs the tests. Every tool call passes the
   **policy gate** first; pushes go to a `warden/` branch only, and Warden waits for CI while the
   job sleeps.
6. Opening the fix PR is an `ask` rule by default: the job waits (up to 24 hours) until someone
   with write access approves it on the dashboard. Warden opens a PR only for a working upgrade
   (tests and CI green); otherwise it delivers its last working state or nothing.

**The pieces:**
- **Durable jobs** (DBOS on Postgres): every LLM call and tool call is a checkpointed step; a crash,
  deploy or VM reboot mid-job resumes where it stopped. Side-effecting tools carry an idempotency
  key, which covers the gap between an effect and its checkpoint.
- **Policy gate:** `.warden/policy.yaml` (or a preset) with `deny`, `ask` and `allow` rules on
  tool, branch, path globs, bump type and files changed. Deterministic code, not a prompt; read
  from the default branch once per job; every decision and its rule land in the audit log.
- **Context manager:** `pinned` mode keeps the rules in the never-compacted system message plus a
  task-state block, and logs per compaction whether each rule survived.
- **Free-tier LLM layer:** Gemini 3.5 Flash-Lite and Groq gpt-oss-120b behind one interface. A
  Postgres budget ledger enforces per-minute and per-day limits and splits the day into pools
  (user jobs vs evals), so one never eats the other. When quota runs out, jobs sleep until the
  reset instead of failing, and the dashboard says "high demand".
- **Multi-user:** GitHub App sign-in (only public repos), one tenant per installation with
  Postgres row-level security as a second guard behind the app's own filters, write access checked
  live with GitHub at every approval, a kill switch and per-person caps.

## Product tour
Screens from the dashboard (captured against the test API, synthetic data).

| | |
|---|---|
| ![Repositories: enable a repo, pick a policy preset, see the effective policy](docs/screenshots/repos.png) | ![Jobs: one per Renovate PR whose CI failed, with the approval inbox](docs/screenshots/jobs.png) |
| **Repositories.** Switch repos on (up to 3 in the beta), pick the standard or strict preset, and see the rules that apply, grouped as never, ask and allowed. | **Jobs.** One job per failing Renovate major PR; jobs waiting for you are at the top. The sidebar shows today's jobs. |
| ![Job page: approval card, timeline of gate decisions, totals and the diff](docs/screenshots/job.png) | ![Settings: sessions and account deletion](docs/screenshots/settings.png) |
| **Job.** Approve or reject the PR, with the cost of the run, every gate decision in the timeline and the diff. | **Settings.** Sign out everywhere, or delete the account and what Warden holds for it. |
| ![Admin: every account with status, last seen and sessions; allow, waitlist, block, sign out; the user-jobs switch](docs/screenshots/admin.png) | |
| **Admin** (admins only). Every account with its status, last seen and sessions; allow, waitlist or block, sign out everywhere, and pause user jobs. | |

## Results
- **Upgrade agent** (frozen setup, 3 runs per repo, scored against hidden tests the agent never
  sees): zod 3, 6, 6 of 9 breaks fixed with 2 of 3 runs delivering a working PR (codemod alone:
  3/9); express 4, 5, 5 of 8 with no working PR yet (codemod alone: 2/8); lru-cache, held out and
  never tuned on, 6, 11, 11 of 11 with 2 of 3 working PRs. One run in three collapses, so the range
  is the honest number. [Report](evals/reports/live-runs-2026-12-04.md).
- **Chaos test:** 50 agent jobs, each with one worker crash (25 random SIGKILLs, 25 crashes inside
  the window between a side effect and its checkpoint): **50/50 completed, 0 duplicate side effects,
  0 duplicate audit rows**; median recovery 5.5 s. A negative control (keys ignored) does produce
  duplicates, so the zero is a real measurement. [Report](evals/reports/chaos-2026-12-02.md).
- **Reboot test on the production VM:** 10 jobs mid-run, `sudo reboot`: **10/10 completed, 0
  duplicates**, the remaining PRs and comments happened once, after boot.
  [Report](evals/reports/chaos-vm-2026-12-02.md).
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

Dashboard (talks to the local API):

```bash
cd dashboard && npm ci
API_URL=http://localhost:8000 NEXT_PUBLIC_API_URL=http://localhost:8000 npm run dev
npm run test:e2e              # Playwright against a fake API
```

Try the runtime without GitHub: `curl -X POST localhost:8000/jobs -H 'content-type: application/json' -d '{"kind":"hello"}'`,
then `curl localhost:8000/jobs/<job_id>` to see status and step history. (Locally the API is open;
in production admin routes need `Authorization: Bearer $WARDEN_API_KEY` and user routes a session.)

Chaos test: `uv run pytest -m chaos` (5 jobs), or
`uv run python -m tests.chaos.harness --jobs 50 --report ../evals/reports/chaos-<date>.md`.

## Deploy
`main` deploys automatically after CI passes: GitHub Actions builds the API image, pushes it to
GHCR, and deploys it over SSH to one always-on Azure VM (Docker Compose with Caddy for HTTPS, Azure
Database for PostgreSQL). The deploy key can only run the deploy script. The dashboard is on
Vercel. See `deploy/`.

## Repo layout
- `api/`: Python backend (FastAPI + DBOS): agent loop, policy gate, LLM layer, GitHub and sandbox
  integrations, accounts and tenancy
- `dashboard/`: Next.js dashboard
- `evals/`: eval runner, hidden tests for the demo repos, reports
- `demo-repos/`: demo TypeScript repos with planted breaking changes
- `docs/architecture.md`: components, one agent turn, durability and policy design

## Related work
_TBD (Phase 4)._

## License
MIT
