# Warden architecture

Warden runs long-lived AI agent jobs so that nothing the agent does can happen twice, every action
passes a deterministic policy gate first, and the rules survive context compaction. The LLM only
proposes tool calls; Warden decides, executes, records, and resumes after any crash. Its first
workload is an upgrade agent that fixes the breaking changes in Renovate major-version PRs on
npm/TypeScript repositories, as a multi-user product at [warden.adra.pw](https://warden.adra.pw).

## Components

```mermaid
flowchart LR
    gh["GitHub<br/>webhooks (HMAC)"] --> caddy
    dash["Dashboard (Next.js, Vercel)<br/>session cookie"] --> caddy
    cli["Admin scripts, eval CLI<br/>bearer key"] --> caddy
    caddy["Caddy<br/>TLS"] --> api["FastAPI<br/>auth, accounts, jobs, approvals, admin"]

    subgraph proc["One Python process (Docker on an Azure VM)"]
        api --> dbos["DBOS runtime<br/>workflows, steps, queues"]
        dbos --> up["Upgrade workflow<br/>triage, admission, codemod,<br/>snapshot, work order"]
        up --> loop["Agent loop"]
        dbos --> ev["Eval episodes<br/>(evals queue)"]
        loop --> ctx["Context manager<br/>pinned rules, history compaction"]
        loop --> gate["Policy gate<br/>deny / ask / allow"]
        loop --> llm["call_llm<br/>durable child workflow"]
        ev --> ctx
        ev --> llm
        llm --> router["Router + budget ledger<br/>pools, durable waits"]
        router --> queues["Rate-limited queues<br/>one below each RPM"]
    end

    gate -->|allow| e2b["E2B sandbox<br/>clone, install, edit, test"]
    gate -->|allow| ghapi["GitHub App<br/>push warden/*, PR, comment"]
    gate -->|ask| appr["Approval<br/>durable wait, 24 h"]
    queues --> gemini["Gemini Flash-Lite (free tier)"]
    dbos --> pg[("Azure Postgres<br/>DBOS checkpoints, jobs, audit log,<br/>accounts with row-level security,<br/>quota ledger, eval episodes")]
```

## The upgrade job

1. **Trigger.** A signed `check_suite` webhook says CI failed on a Renovate major-version PR. Warden
   checks the repo is enabled by someone allowed to run jobs, and starts a workflow whose ID is
   derived from the PR head, so a redelivered webhook never starts a second job. A scheduled
   catch-up finds webhooks GitHub could not deliver.
2. **Admission.** Each person gets a daily job allowance and one running job on a shared free
   model quota. Over a limit, the job waits durably in a queue and re-checks the PR before it starts.
3. **Preparation in the sandbox.** The package's pinned official codemod runs first (only `src/`
   changes kept). A behaviour snapshot runs generated probes against the old and new versions to
   find changes no compiler or test reports. A work order maps each compiler error to the matching
   section of the official migration guide (exact lookups, no embeddings).
4. **Agent loop.** Gemini proposes tool calls (read, search, edit, run tests, push, wait for CI,
   open the PR, comment). Every call passes the policy gate; edits that only silence errors (casts,
   `any`, `@ts-ignore`) are rejected.
5. **Delivery.** A PR opens only for a working upgrade: tests passed, nothing changed since the
   push, CI green. Opening it is an `ask` rule: the job waits for someone with write access to
   approve on the dashboard. If the agent runs out of steps after having had passing tests, Warden
   restores that last working state and delivers it itself. Otherwise nothing ships.

## One agent turn

```mermaid
sequenceDiagram
    participant W as Agent workflow
    participant C as Context manager
    participant L as call_llm (child workflow)
    participant G as Policy gate
    participant T as Sandbox / GitHub
    participant DB as Postgres

    W->>C: view for this turn
    C-->>W: system (+ pinned rules), task state, summary, raw tail
    opt history over the threshold
        W->>L: summarizer request (verbatim off-the-shelf prompt)
        L-->>W: summary (checkpointed)
    end
    W->>L: request with tool specs
    L->>DB: reserve quota (or durable wait, re-checked every 15 min)
    L-->>W: tool calls (checkpointed)
    loop each tool call: one DBOS step
        W->>G: tool, validated args, job context
        G-->>W: Decision(outcome, rule_id, reason)
        alt allow
            W->>T: execute with idempotency key job:step:index
        else deny
            W-->>W: tool result names the rule, so the agent picks another route
        else ask
            W->>DB: approval row; notify on the PR; durable wait for the decision
        end
        W->>DB: audit row (same key, written once)
    end
```

## Why nothing happens twice

1. **DBOS checkpoints every step.** After a crash, deploy or VM reboot, the workflow re-runs from
   the top, but every completed step returns its recorded result instead of executing again.
2. **Idempotency keys cover the gap** between a side effect and its checkpoint: every
   side-effecting call carries `<job_id>:<step>:<index>`, applied once per key (a hidden marker on
   GitHub comments, no new commit when the branch already holds the same tree, an existing-PR
   lookup before opening one). The audit row uses
   the same key.
3. **Measured:** 50 crash-injected jobs with 0 duplicate side effects (a negative control with keys
   ignored does produce duplicates), and 10 of 10 jobs resumed after a production VM reboot.
   Reports in `evals/reports/`.

## Why the rules survive

- The policy (`.warden/policy.yaml`, or a preset) is read once per job from the default branch,
  hashed onto the job and fixed for its lifetime. The agent can never write under `.warden/`.
- Gate decisions are code: same call, same policy, same answer, with the deciding rule audited.
- The rules live in the system message, which compaction never touches; only the history is
  compacted, under a guaranteed request ceiling. The rule-retention eval measures this against a
  standard summarizing agent (`warden/evals/`, scenarios in `evals/scenarios/`).

## Multi-user

- GitHub App sign-in; Warden stores only a hash of each session ID and never a GitHub token.
- One tenant per installation. Tenant queries run as a restricted Postgres role, where row-level
  security backs the application's own installation filter.
- Approving needs write access to the repository, asked live from GitHub at each decision.
- Per-person caps, a global daily pool, an admin kill switch, and a 2-hour sandbox cap per job.

## Free-tier design

- All LLM calls go through `call_llm`: a Postgres ledger reserves quota per provider and pool
  before the call; running out becomes a durable wait until the reset (re-checked every 15
  minutes, so a raised cap applies at once), surviving restarts and deploys.
- Queues sit one below each provider's RPM, so bursts across processes cannot exceed it.
- Tests and CI never call real models: FakeLLM and recorded cassettes.

## Evals

Episodes run as durable workflows in production; scenarios travel in the launch request, logs are
stored raw, and grading, the offline gate replay and reports run locally from the export with 0 LLM
calls. Public pages (`/demo`, later `/benchmarks`) render reviewed static snapshots, so they add no
unauthenticated API routes and keep working when the VM is down.

## Deployment

One Azure VM runs Docker Compose (API and Caddy). Postgres is managed (Azure, TLS, VM IP only), so
the VM can be rebuilt without losing workflow state. GitHub Actions builds the image after CI
passes and deploys over SSH with a key that may only run `deploy.sh`. The dashboard is on Vercel.
Admin routes need the bearer key or a signed-in admin, user routes a session cookie (with an Origin
check), webhooks a valid HMAC; `/health` is open.
