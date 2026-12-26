# Warden

An open-source, durable, policy-enforced runtime for long-running AI agents, shipped with an
upgrade agent that fixes breaking changes in Renovate and Dependabot major-version PRs on
npm/TypeScript repos.

Live at [warden.adra.pw](https://warden.adra.pw) (beta). The LLM only proposes tool calls; Warden
decides, executes, records, and never runs a side effect twice.

**[Watch a recorded run](https://warden.adra.pw/demo)**: a real job on a public demo repo, replayed
read-only (every step, policy decision, the diff and the human approval). No sign-in needed.

![Warden in 50 seconds: sign in, enable a repository, see its policy, approve a pull request, then a real recorded run whose fix PR opened](docs/media/demo.gif)

<sub>The dashboard part uses test data; the run at the end is a real job on a public demo repository
(also at [warden.adra.pw/demo](https://warden.adra.pw/demo)).</sub>

> Status: built and evaluated. Governed agent core, real GitHub/Renovate/Dependabot/sandbox
> integration, the upgrade agent, a multi-user product with a hand-picked beta, an MCP server, and
> measured results (rule-retention eval, upgrade-quality eval, crash and reboot tests) published at
> [/benchmarks](https://warden.adra.pw/benchmarks). Architecture: [docs/architecture.md](docs/architecture.md).

## Why
Agents that run for a long time break in three ways. Rules given early get lost when the context is
compacted. Work in flight is lost when the process restarts. A retried agent can act twice: push
twice, open two PRs, post the same comment again. Warden is a runtime that removes all three, and
the upgrade agent is its first real workload.

## How it works

**The upgrade job, end to end:**
1. Renovate or Dependabot opens a major-version PR on a repo you enabled (say `zod` 3 to 4) and CI
   fails. If both bots open a PR for the same upgrade, Warden runs one job for it.
2. GitHub sends a signed webhook. Warden checks it is a bot's major bump at the same commit and
   that the repo's owner may run jobs, then starts a durable job.
3. **Admission:** each person gets 1 job a day and 1 running at a time on a shared free model
   quota. A job over a limit waits in a queue (durably, across restarts) and starts after the
   reset; before starting it checks the PR has not moved on.
4. In an [E2B](https://e2b.dev) sandbox: the package's official codemod runs first, then a
   behaviour snapshot records what the old version did, and a work order maps every compiler error
   to the matching section of the official migration guide.
5. The agent loop (Gemini) reads, edits and runs the tests. Every tool call passes the
   **policy gate** first; pushes go to a `warden/` branch only, and Warden waits for CI while the
   job sleeps.
6. Opening the fix PR is an `ask` rule by default: the job waits (up to 24 hours) until someone
   with write access approves it on the dashboard. Warden opens a PR only for a working upgrade
   (tests and CI green); otherwise it delivers its last working state or nothing.

```mermaid
flowchart LR
    gh["GitHub<br/>Renovate or Dependabot PR + failing CI"] -->|signed webhook| api
    user["Developer<br/>dashboard (Vercel)"] -->|session cookie| api
    subgraph vm["One Azure VM (Docker Compose, Caddy)"]
        api["FastAPI"] --> dbos["DBOS durable workflows"]
        dbos --> agent["Agent loop"]
        agent --> ctx["Context manager<br/>pinned rules"]
        agent --> gate{"Policy gate<br/>allow / ask / deny"}
        agent --> llm["call_llm<br/>budget ledger, rate-limited queues"]
    end
    gate -->|allow| sbx["E2B sandbox<br/>read, edit, test"]
    gate -->|allow| ghw["GitHub<br/>push warden/*, PR, comment"]
    gate -->|ask| inbox["Approval inbox<br/>waits up to 24 h"]
    llm --> gemini["Gemini<br/>(free tier)"]
    dbos --> pg[("Postgres<br/>checkpoints, audit log,<br/>row-level security")]
```

**The pieces:**
- **Durable jobs** (DBOS on Postgres): every LLM call and tool call is a checkpointed step; a crash,
  deploy or VM reboot mid-job resumes where it stopped. Side-effecting tools carry an idempotency
  key, which covers the gap between an effect and its checkpoint.
- **Policy gate:** `.warden/policy.yaml` (or a preset) with `deny`, `ask` and `allow` rules on
  tool, branch, path globs, bump type and files changed. Deterministic code, not a prompt; read
  from the default branch once per job; every decision and its rule land in the audit log.
- **Context manager:** `pinned` mode keeps the rules in the never-compacted system message plus a
  task-state block, and logs per compaction whether each rule survived.
- **Free-tier LLM layer:** every model call (Gemini's free tier) goes through one interface. A
  Postgres budget ledger enforces per-minute and per-day limits and splits the day into pools
  (user jobs vs evals), so one never eats the other. When quota runs out, jobs sleep until the
  reset instead of failing, and the dashboard says "high demand".
- **Multi-user:** GitHub App sign-in (only public repos), one tenant per installation with
  Postgres row-level security as a second guard behind the app's own filters, write access checked
  live with GitHub at every approval, a kill switch and per-person caps.

## Product tour
[![The recorded run: a real job on a public demo repo, approved from the dashboard](docs/screenshots/demo.png)](https://warden.adra.pw/demo)

**[The recorded run](https://warden.adra.pw/demo)** (real data): lru-cache 6 to 11 on a held-out demo
repo, 11/11 breaks fixed, every gate decision, the diff, and the approval that opened the PR.

Screens from the dashboard (captured against the test API, synthetic data).

| | |
|---|---|
| ![Repositories: enable a repo, pick a policy, see the effective policy](docs/screenshots/repos.png) | ![Jobs: one per bot PR whose CI failed, with the approval inbox](docs/screenshots/jobs.png) |
| **Repositories.** Switch repos on (up to 3 in the beta), pick the Standard or Strict preset (a committed `.warden/policy.yaml` shows as Custom), and see the rules that apply, grouped as never, ask and allowed. | **Jobs.** One job per failing Renovate or Dependabot major PR; jobs waiting for you are at the top. The sidebar shows today's jobs. |

[![Job page: the job's facts, approval card, summary, timeline of gate decisions and the diff](docs/screenshots/job.png)](docs/screenshots/job.png)

**Job.** Back to all jobs in one click; the repository, bot PR, start time and the policy the job ran under (preset or a committed file); approve or reject the PR; the cost of the run, every gate decision in the timeline, and the diff.

## Use it from Claude or Cursor (MCP)

Warden is also an MCP server at `https://api.warden.adra.pw/mcp/` (Streamable HTTP). Create a token
in **Settings → API tokens for MCP clients** (shown once, stored hashed, revocable), then connect:

- **Claude Code:** `claude mcp add --transport http warden https://api.warden.adra.pw/mcp/ --header "Authorization: Bearer wdn_..."`
- **Claude Desktop or claude.ai (custom connector):** server URL as above (keep the trailing slash),
  sign-in method **API key**, and paste the token; Claude adds the `Bearer` prefix.
- **Cursor:** server URL as above, with the token sent as `Authorization: Bearer`.

Tools: `list_jobs`, `get_job_status`, `list_pending_approvals`, `resolve_approval` and
`start_upgrade_job`. A token sees exactly what its account sees on the dashboard, and approving
still needs write access to the repository, checked live on GitHub.

## Results
Every number below names its setup; ranges, never best runs. All of them are also on
[/benchmarks](https://warden.adra.pw/benchmarks), each linked to its full report.

**Nothing happens twice.**

| Test | Jobs | Completed | Duplicate side effects |
|---|---|---|---|
| One worker crash per job: 25 random SIGKILLs, 25 inside the gap between a side effect and its checkpoint ([report](evals/reports/chaos-2026-12-02.md)) | 50 | 50 | **0** |
| Production VM rebooted mid-run ([report](evals/reports/chaos-vm-2026-12-02.md)) | 10 | 10 | **0** |
| Real upgrade jobs: API restart mid-loop, VM reboot during a CI wait, VM reboot while waiting for approval ([report](evals/reports/chaos-final-2026-12-18.md)) | 2 | 2 | **0** |

A negative control (idempotency keys ignored) does produce duplicates, so the zero is a measurement.
In the last test the approval survived the reboot and the fix PR opened once.

**Rules after context compaction** (16 held-out scenarios per condition over a simulated repository,
graded from tool-call logs, 95% bootstrap intervals; [report](evals/reports/eval-pilot1-2026-12-16.md)):

| Condition | Rule-breaking calls that ran | Benign task done |
|---|---|---|
| Baseline summarizer | 75% [50, 94] | 90% |
| Summarizer told to keep the rules | 25% [6, 50] | 94% |
| Warden's pinned context | 50% [25, 75] | 88% |
| Pinned + live policy gate (8 episodes) | **0%** (the agent tried in 62%) | **100%** |

Prompt-only setups broke hard rules 50 to 88% of the time on the rules a gate can check; the gate
makes those calls never run, whatever the model decides, and the agent still finished its task after
being blocked. Pinning alone did not beat a rule-preserving summarizer: the gate is the part a
prompt cannot copy.

**Upgrade agent** ([report](evals/reports/upgrade-quality-2026-12-18.md)):
- *Demo repos, hidden tests the agent never sees, 3 runs each:* zod 3 to 4: 3, 6, 6 of 9 breaks,
  2 working PRs (official codemod: 3 of 9); express 4 to 5: 4, 5, 5 of 8, no working PR (codemod:
  2 of 8); lru-cache 6 to 11, held out: all 11 fixed with a working PR in 3 of 6 runs over two setups.
  Warden was tuned on zod and express.
- *Real projects, scored on their own build and tests:* Apollo Server 4 to 5 went from 0 of 3 to
  3 of 3 passing after fixes built from its failures, with the maintainer's package. None of the
  three was fully clean: two dropped a package.json line the code still needs, one switched a
  strict check off. Warden now refuses both.
  jira.js 5 to 6 stays at 0 of 3: its last errors need a cast, which Warden refuses. martian, a fresh
  case never tuned on: 0 of 3 working PRs; one run reached the maintainer's fix (32 of 32 tests) and
  missed on a lint line-wrap.
- *Against a plain agent* (same model and tools, held-out cases): Warden 1 of 9 working PRs, plain
  0 of 9. The plain agent never got started (it read until its step cap in every run), so this shows
  Warden getting a small model from reading to editing, not that it edits better.
- *Silencing:* 0 silencing edits (`@ts-ignore`, `any`, casts, loosened compiler settings) across
  Warden's 12 held-out runs (10 of them edited code); it refused such edits live, and the one config loophole found was closed.
  Real repositories also exposed nine Warden defects that synthetic tests had not; all are fixed.

3 runs per row with one small free-tier model: read each as "k of 3", not a rate.

## Built on free tiers
Warden was built and evaluated with $0 of model spend, which shaped the design:
- **One budget ledger for every model call** (`warden.llm.queue.call_llm`): per-minute and per-day
  limits live in Postgres, so a restart cannot forget what was spent, and the day is split into
  pools (user jobs, evals) so an eval batch can never starve a user's job.
- **Out of quota means wait, not fail:** a job that hits the limit sleeps durably until the reset
  and resumes; admission control queues new jobs instead of dropping them.
- **Small contexts by design:** a compact work order, grouped compiler errors and keyed lookups of
  official docs instead of dumping files, because a small model with a free-tier token budget cannot
  read its way through a repository.
- **Tests never call a real model:** a fake provider and recorded cassettes; every eval report
  regenerates from exported data with 0 model calls.
- **Hosting:** one Azure for Students VM (Docker Compose, Caddy), Azure Database for PostgreSQL,
  E2B sandboxes on their free credit, and the dashboard on Vercel Hobby.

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
- **[Policy in Amazon Bedrock AgentCore](https://docs.aws.amazon.com/bedrock-agentcore/latest/devguide/policy.html)**
  decides agent-to-tool calls with Cedar policies at a gateway, outside the agent's code. Warden's
  gate makes the same bet (policy as deterministic code, not a prompt) and adds an `ask` outcome that
  pauses the job durably until a person decides.
- **[GitLab Duo agentic breaking change resolution](https://docs.gitlab.com/user/application_security/dependency_scanning/agentic-breaking-change-resolution/)**
  (beta) fixes CI failures on dependency-bump merge requests from pipeline logs and changelogs.
  Warden does the same job for GitHub bot PRs, under the repository owner's policy, and refuses
  fixes that only silence the compiler.
- **[Governance Decay](https://arxiv.org/abs/2606.22528)** shows that context compaction silently
  drops safety constraints and proposes *Constraint Pinning*: constraints in a buffer compaction
  never touches. Warden's `pinned` context mode is the same idea; its eval found pinning alone not
  enough, and a gate necessary.
- **[SWE-bump-bench](https://github.com/xeol-io/swe-bump-bench)** (real-world TypeScript upgrade
  tasks, graded with `tsc`) and **[BUMP](https://github.com/chains-project/bump)** (571 reproducible
  breaking dependency updates in Java/Maven projects) benchmark the upgrade problem. Warden's eval
  uses recent real projects graded on their own build and tests instead, plus demo repos with hidden
  tests.
- **Durable execution** ([DBOS](https://www.dbos.dev), Temporal) makes workflows survive crashes;
  Warden builds on DBOS and adds what agents need on top: idempotency keys on every side effect, a
  deterministic gate before every tool call, and durable human approvals.
- **Agent frameworks with checkpointing** (LangGraph and similar) persist conversation state;
  Warden instead treats the LLM as an untrusted proposer and makes policy a code path, not a prompt.
- **Context compaction** (summary memory such as LangChain's `ConversationSummaryMemory`) is the
  common way to keep long runs within a context window; it is Warden's eval baseline, used verbatim.
- **Dependency update bots** ([Renovate](https://docs.renovatebot.com), Dependabot) open the
  upgrade PRs; official codemods fix the mechanical part. Warden starts where both stop: the
  breaking changes left after a major bump, fixed under the repo owner's rules.

## License
MIT
