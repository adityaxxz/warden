# Warden architecture (end of Phase 2)

Warden runs long-lived AI agent jobs so that nothing the agent does can happen twice, every action
passes a deterministic policy gate first, and the rules survive context compaction. The LLM only
proposes tool calls; Warden decides, executes, records, and resumes after any crash.

## Components

```mermaid
flowchart LR
    client["Client<br/>(dashboard, MCP, curl)"] -->|"HTTPS, Bearer key (D-20)"| caddy["Caddy<br/>TLS, reverse proxy"]
    caddy --> api["FastAPI<br/>/health /jobs /budget"]

    subgraph proc["One Python process (Docker container on the VM, D-17)"]
        api --> dbos["DBOS runtime<br/>workflows, steps, queues"]
        dbos --> loop["Agent workflow<br/>(plain Python loop, D-05)"]
        loop --> ctx["Context manager<br/>none / summarize / pinned"]
        loop --> llm["call_llm<br/>durable child workflow"]
        llm --> router["Router + budget ledger<br/>quota pools, fallback (D-14, D-15)"]
        router --> queues["Rate-limited DBOS queues<br/>llm_gemini 14/min, llm_groq 29/min"]
        loop --> gate["Policy gate<br/>deny / ask / allow (D-06)"]
        gate --> tools["Tool backend<br/>fake repo now, E2B + GitHub in Phase 3"]
    end

    queues --> gemini["Gemini 3.5 Flash-Lite"]
    queues --> groq["Groq gpt-oss-120b"]
    llm -.-> cassettes[("Cassettes<br/>recorded responses")]

    dbos --> pg[("Postgres (Azure B1MS, D-18)<br/>dbos schema: workflow + step checkpoints<br/>jobs, audit_log, llm_usage")]
    gate --> pg
    router --> pg
```

## One agent turn

```mermaid
sequenceDiagram
    participant W as Agent workflow
    participant C as Context manager
    participant L as call_llm (child workflow)
    participant G as Policy gate
    participant T as Tool backend
    participant DB as Postgres

    W->>C: view for this turn
    C-->>W: system (+ pinned rules), summary, raw tail
    opt over the threshold and folding provably shrinks the context
        W->>L: summarizer request (verbatim off-the-shelf prompt)
        L-->>W: summary (checkpointed)
    end
    W->>L: request with tool specs
    L->>DB: reserve budget (or durable sleep until reset)
    L-->>W: tool calls (checkpointed)
    loop each tool call: one DBOS step
        W->>G: tool, validated args, job context
        G-->>W: Decision(outcome, rule_id, reason)
        alt allow
            W->>T: execute with idempotency key job:step:index
        else deny
            W-->>W: tool result names the rule, so the agent picks another route
        else ask
            W-->>W: job ends as blocked (approval inbox in Phase 3)
        end
        W->>DB: audit row (same key, written once)
    end
```

## Why nothing happens twice

1. **DBOS checkpoints every step.** After a crash, the workflow re-runs from the top, but every
   completed step (LLM call, tool call) returns its recorded result instead of executing again.
2. **The gap is covered by idempotency keys.** A crash after a tool's effect but before DBOS records
   the step makes that step run again. Every side-effecting call carries the key
   `<job_id>:<step>:<index>`; the backend applies the effect once per key and returns the first
   result. The audit row uses the same key, so the log is exactly-once too.
3. **Proven by chaos runs** (`api/tests/chaos/`): real worker processes are killed at random
   points and inside that gap; a negative control (keys ignored) shows the harness does detect
   duplicates when protection is missing. Reports in `evals/reports/`.

## Why the rules survive

- The policy file (`.warden/policy.yaml`) is read once per job from the default branch, hashed onto
  the job, and fixed for the job's lifetime. The agent can never write under `.warden/`.
- Gate decisions are code: same call, same policy, same answer, with the deciding rule audited.
- In `pinned` mode the rules live in the system message, which compaction never touches, plus a
  deterministic task-state block. Every compaction logs whether each rule's text survived, which is
  what the Phase 4 eval measures across conditions.

## Free-tier design

- All LLM calls go through `call_llm`: a Postgres ledger with an advisory lock reserves quota per
  provider and pool before the call; running out becomes a durable `DBOS.sleep` until the provider's
  reset, which survives restarts and deploys.
- Queues sit one below each provider's RPM, so bursts across processes cannot exceed it.
- Tests and CI never call real models: FakeLLM and recorded cassettes.

## Deployment

One Azure B2ats v2 VM runs Docker Compose (API + Caddy). Postgres is managed (Azure B1MS, TLS, VM
IP only), so the VM can be rebuilt without losing workflow state. GitHub Actions builds the image
after CI passes and deploys over SSH with a key that may only run `deploy.sh` (D-19). Every API
route except `/health` requires the bearer key (D-20).
