# Engineering journal

One entry per checkpoint. Drafted by Claude Code, edited by the developer.

---

## Entry 0: Why Warden exists (2026-12-01)

**The problem.** Long-running agents compress their history to fit the context window, and rules
given early in a run get lost. On the ConstraintRot benchmark, violations went from 0% with the rule
in context to about 30% after compaction, and up to 59% for some models. On top of that, most agent
frameworks lose in-flight work and pending human approvals when the process restarts, and a retried
agent can push or open a PR twice.

**The bet.** Treat the LLM as a proposer, not an actor. A durable runtime (DBOS on Postgres) records
every finished step, a deterministic policy gate decides every action, pinned rules are never
summarized away, and idempotency keys make side effects happen at most once. Prove it on a real job:
fixing breaking changes in Renovate major-version PRs, and measure it with an eval that costs $0.

**Why me, why now.** _TODO (developer): your personal motivation, in your own words, e.g. EnginPilot
internship work on idempotent, replayable agent execution, or Adra-AI hitting context limits._

---

## Checkpoint 1.1: Scaffold the monorepo (2026-12-01)

**Built.** The monorepo layout from the plan: `api/` as a uv project pinned to Python 3.12 with
ruff (strict rule set including annotations and bandit checks), pyright in strict mode and pytest;
empty packages for every future module; placeholder folders for the dashboard, evals and demo repos;
a docker-compose Postgres 16 for local work; `.gitignore`, `.env.example`, MIT license, README, and
the decision log.

**Decisions.** D-01: keep "Warden" as the brand; PyPI `warden` is taken, so `warden-runtime` is held
in reserve. D-03: npm/TypeScript only, because that is where SWE-bump-bench, official codemods and
fast tests exist.

**Notes.** System Python is 3.11, so uv installs and pins 3.12 for the project instead of changing the
machine. Pyright starts in strict mode from day one; it is far cheaper to keep a codebase strict than
to make it strict later. One trivial import test exists so `pytest` exits 0 instead of 5 ("no tests").

**Next.** Checkpoint 1.2: FastAPI plus a DBOS hello-world workflow that survives a process kill.

---

## Checkpoint 1.2: Durable hello-world workflow (2026-12-01)

**Built.** FastAPI app with `GET /health`, `POST /jobs` (returns `job_id` immediately with 202 and
starts a workflow) and `GET /jobs/{id}` (status plus step history). DBOS 3.7 launches inside the
FastAPI lifespan and stores its checkpoints in a `dbos` schema. The `hello` workflow runs three
steps with a durable sleep (120 s by default) between steps 2 and 3. A `jobs` table is created by
the first Alembic migration. Logs are JSON with `job_id` on every line.

**Decision.** D-02: DBOS over Temporal, Restate and LangGraph's checkpointer, because it is a
library on our existing Postgres and fits one Eco dyno.

**Design choices.** `job_id` is the DBOS workflow ID, set with `SetWorkflowID` before starting the
workflow. The job row is written by the workflow's first step (an idempotent insert), not by the
HTTP handler, so a crash between "insert row" and "start workflow" can never leave an orphan job.
Step history comes from DBOS's own records, so there is one source of truth.

**Proof.** The integration test starts uvicorn as a real subprocess, posts a job, waits for step 2,
hard-kills the process during the sleep, restarts it, and checks the job finishes with step 1, 2 and
3 markers each written exactly once.

**What broke.**
- DBOS 3.x no longer takes a `fastapi=` argument, so it is launched and destroyed from the FastAPI
  lifespan. Lesson: read the installed library's code, not old docs.
- Alembic 1.20 reads `alembic.ini` without `%%` escaping, so log lines printed the format string.
- Pyright strict flags `Iterator` return types on `@contextmanager` as deprecated; `Generator` is used.

**Open risk for 1.3.** DBOS only recovers workflows whose application version matches the running
code, and by default that version is a hash of the workflow source. On Heroku, any deploy that
changes workflow code would stop old in-flight workflows (and pending approvals) from resuming. This
needs a decision before the production crash test.

**Next.** Checkpoint 1.3: Procfile, CI and deploy workflows, `audit_log` table, production crash test.

---

## Checkpoint 1.3: Deploy pipeline and observability base (2026-12-01)

**Built.** `api/Procfile` (uvicorn web process, `alembic upgrade head` as the release phase). A CI
workflow (ruff, format check, pyright strict, pytest against a Postgres 16 service, so the
kill/restart test runs in CI too). A deploy workflow that runs only after CI passes on `main`, pushes
to Heroku and checks `/health`. An append-only `audit_log` table (migration `0002`) with a writer
that stores a sha256 of the canonical JSON arguments. A first draft of `docs/runbook.md`.

**Decisions.** D-08: the audit log lives in Postgres and the dashboard renders it. D-16: the DBOS
application version is pinned through `WORKFLOW_VERSION`, so deploys don't strand in-flight runs.
Minor: deploy the monorepo with `heroku-buildpack-monorepo` (`APP_BASE=api`) plus the official
Python buildpack, which installs straight from `uv.lock`; no Dockerfile, no subtree split.

**What broke / what I caught.**
- Neon's default connection string uses the PgBouncer pooler, which breaks the `LISTEN/NOTIFY` that
  DBOS uses. Switched to the direct endpoint.
- With `DATABASE_URL` in the repo-root `.env` pointing at Neon, tests would have migrated and written
  to production. `tests/conftest.py` now forces `TEST_DATABASE_URL` (default local Postgres).
- I ran `alembic upgrade head` by hand once and it migrated Neon instead of local (harmless: it only
  created the tables the first release would create). Lesson: plain CLI commands follow `.env`, so
  keep `.env` local and production URLs only in Heroku config.
- Eco dynos sleep after 30 minutes idle. A durable sleep that expires while asleep resumes on the
  next request. Acceptable for v1; documented in the runbook.

**Production checks (2026-12-01).** `/health` returned `{"status":"ok"}`. Crash test: job
`f214d1d4` started at 09:13:28Z, steps 1 and 2 ran, the durable sleep began, and `heroku ps:restart`
sent SIGTERM at 09:13:32Z. The new dyno booted and DBOS recovered the workflow at 09:13:36Z. The
sleep ended at 09:15:28Z, exactly 120 s after it began (the deadline is stored, not restarted), and
step 3 and `finish_job` ran. Logs show `step_one`, `step_two` and `step_three` once each.

**Observed during the crash test.** The "durable sleep started" log line appears twice, because it
sits in the workflow body, which DBOS replays on recovery (steps are skipped, plain code re-runs).
Harmless here, but a clear lesson: anything with side effects, including notifications, must live
in a step. The first deploy's `/health` check in `deploy.yml` failed on my own bug (`curl -n` with
no `.netrc` and `-s` hiding the error) while the app itself was fine; fixed to fail loudly.
The dyno came up as Basic ($7/month) rather than Eco ($5); flagged to the developer.

**Next.** Checkpoint 1.4: the free-tier LLM layer (providers, budget ledger, router, cassettes).

---

## Checkpoint 1.4: Free-tier LLM layer (2026-12-01)

**Built.** One provider interface with Gemini (REST `generateContent`) and Groq (OpenAI-compatible)
implementations on plain `httpx`, plus a scripted FakeLLM. Token estimates run before every call:
tiktoken `o200k_harmony` for gpt-oss, a padded character estimate for Gemini. A pure `check_budget`
function holds every rule (per-minute, per-day, per-pool, per-request, provider blocks). A Postgres
ledger (`llm_usage`, `llm_provider_state`, migration 0003) books estimates under an advisory lock and
settles real usage. The router has two policies, `pinned_model` and
`prefer_gemini_with_groq_fallback`. A DBOS workflow `llm_call` turns "no budget" into a durable
sleep until the reset and runs each HTTP call on a rate-limited queue. Cassettes record the exact
request and response bodies, never keys. `GET /budget` reports usage.

**Decisions.** D-04 (6K eval / 12K job context), D-14 (demo vs eval pools), D-15 (Groq fallback
under 7K, never in evals). Minor: plain `httpx` instead of SDKs, for header access and exact cassettes.
`GROQ_API_KEY_TEST` (a second account) is not used: pooling accounts to dodge free-tier limits
likely breaks provider terms and would undermine the "free tier" claim.

**Smoke test (2 real requests, local DB).**
- Gemini `gemini-3.5-flash-lite`: "Hello, Warden.", 19 input / 4 output tokens, no thinking tokens.
- Groq `openai/gpt-oss-120b`: "Hello, Warden!", 93 input / 31 output (reasoning at `low`).
  Headers: 999/1000 requests left, 7651/8000 tokens this minute.

**What broke.**
- DBOS 3.7 removed direct `Queue(...)` construction: queues are registered in the system database
  with `DBOS.register_queue` after launch.
- `register_queue` refuses to run on an event loop, so the FastAPI startup crashed. The kill/restart
  integration test caught it (the app would not boot). Fixed with `asyncio.to_thread`.
- My in-process test launched DBOS without the pinned version and registered a code-hash version as
  "latest" in the local DB. Fixed the test and removed the stray row (local only).
- The Groq estimator undercounted input by about 3x on a tiny prompt: gpt-oss's Harmony template adds
  about 66 hidden tokens per request. Added a fixed overhead and a regression test using the real
  smoke-test numbers. Lesson: for a hard cap, measure the real tokenizer path once before trusting
  any estimate.
- Groq's daily request quota is a rolling bucket (one request back every 86.4 s), not a midnight
  reset. The UTC-day ledger is more conservative than reality, which is the safe direction.

**Tuning to revisit.** The Gemini character estimate is about 1.7x real on prose. Fine for safety,
but it shrinks the effective 12K job budget; tune once real upgrade calls give data.

**Next.** Phase 2, Checkpoint 2.1: agent loop with fake tools (D-05).

---

## Phase 1 summary (2026-12-01)

Warden now has a production base on a $5 Eco dyno and Neon Free: durable jobs that survive
`heroku ps:restart` mid-sleep with each step run exactly once, CI that runs a real kill/restart test
on every push, an append-only audit log, and a free-tier LLM layer that cannot overspend. Quota
exhaustion becomes a durable wait, evals cannot eat the demo's reservation, and every real response
is recorded. Total LLM spend so far: $0 (2 smoke requests on free tiers).

---

## Checkpoint 1.5: Migrate backend from Heroku to Azure VM (2026-12-01)

**Why.** Heroku Eco dynos sleep after 30 minutes idle, so webhooks and the dashboard would hit cold
starts (D-17). An always-on VM then made Neon unaffordable to keep awake (D-18: Azure Database for
PostgreSQL B1MS), and a public deploy path needed SSH reachable from GitHub (D-19: key-only SSH,
hardened).

**Provisioned** (with `az`, at the developer's request, after creating the missing budget): budget
`warden-credit` ($100/year, alerts at 10/25/50%), `warden-vm` (B2ats v2, Ubuntu 24.04, 887 MB RAM,
P6 disk) at `warden-api.indiasouthcentral.cloudapp.azure.com`, NSG 22/80/443, Postgres
`warden-pg-2b89` (B1MS, PG 16, TLS, VM IP only), four GitHub secrets. The student subscription only
allows five regions; India South Central was the closest with both free sizes.

**Built.** `api/Dockerfile` (uv, non-root, tokenizer baked in, healthcheck), `deploy/docker-compose.yml`
(api + Caddy + one-off migrate, memory limits, log rotation), `deploy/Caddyfile` (automatic HTTPS),
`deploy/setup-vm.sh` (idempotent bootstrap: Docker, 2 GB swap, ufw, sshd hardening, fail2ban,
unattended upgrades with a 03:00 IST reboot window), `deploy/deploy.sh` (forced-command target:
validates input, pulls the image with the job's short-lived token, migrates, restarts, waits for
health, rolls back on failure), and a new `deploy.yml` (build to GHCR, SSH deploy, confirm the commit
on `/health`). `/health` now reports the running commit. Procfile and the Heroku deploy removed.

**Proof.**
- `setup-vm.sh`: 18 changes on the first run, 0 on the second (later 1, when only `deploy.sh` changed).
- Hardening: password login refused, root login off, fail2ban active. The deploy key cannot run a
  command, open a shell, or forward a port ("administratively prohibited").
- VM to Postgres: TLS 1.3. From the developer's PC: blocked (timeout).
- First deploy: green; `https://.../health` serves `bad0a48` with a valid Let's Encrypt certificate.
  Memory: api about 100 MB, Caddy about 26 MB.
- Reboot test: hello job slept through `sudo reboot` (VM back in 28 s, containers restarted by Docker),
  finished exactly 120 s after its sleep began, and each step logged once.

**What broke.**
- **`httpx` was a dev dependency but the LLM providers import it at runtime.** Every test passed
  locally because dev dependencies are always installed; the production image crashed on import.
  Building the image locally before the first deploy caught it. It never reached Heroku, whose last
  release predated the 1.4 code. Lesson: build and run the production artifact, not just the tests.
- **Caddy served 503 for about 30 s after each deploy.** Its active health check fired before the API
  was listening, marked the only upstream down, and waited for the next check. Replaced with
  `lb_try_duration` (hold requests while the API restarts). Also moved the Caddyfile to a directory
  mount: `deploy.sh` replaces the file, and a single-file bind mount keeps showing the old inode.
- PowerShell gave the new SSH keys a literal `""` passphrase; regenerated from bash and verified.
- `az` runs through cmd.exe on Windows, which broke URLs containing `&` and some queries; and this
  CLI version renamed two Postgres flags. Every failure stopped before creating anything.
- Windows curl (schannel) rejected the fresh certificate with `SEC_E_INTERNAL_ERROR` (a revocation
  lookup issue); OpenSSL clients verified it fine.
- No budget existed even though one was believed to be set up; checking with the API before creating
  billable resources caught it.

**Minor choices.** Image built for amd64 only (the VM is x86_64). The GHCR token is the deploy job's
own short-lived `GITHUB_TOKEN`, passed on stdin, so the VM stores no registry credentials.

**Caddy fix, measured.** `/health` polled every second through the next deploy (`a511d91`):
55 of 56 samples returned 200 and one returned 502, a single 3 s gap while the old API container stopped
and the new one started, down from about 30 s of 503s. That deploy also recreated Caddy (its mount
changed), so later API-only deploys should do no worse. True zero downtime would need two API replicas;
not worth the memory on an 887 MB VM.

**Cut-over.** Heroku `warden-api` scaled to 0 dynos; `HEROKU_API_KEY` and `HEROKU_APP_NAME` GitHub
secrets deleted. Azure Postgres is at migration head with Warden tables and the DBOS schema; nothing
was copied from Neon (only test jobs lived there).

**Open.** Budget `warden-credit` confirmed ($100/year, alerts 10/25/50%, $0 spent). The per-service
Cost Management query returns NotFound because Azure has not indexed the new subscription yet; recheck
on 2026-12-02 that only the public IP shows a charge.

---

## Checkpoint 2.1: Agent loop with fake tools (2026-12-02)

**Decision.** D-05: the loop is plain Python inside a DBOS workflow, not LangGraph or an agent SDK.
DBOS stays the only state store, and every LLM call keeps going through `call_llm` (ledger, quota
waits, fallback, cassettes).

**Built.**
- `warden/tools/specs.py`: the seven planned tools plus a `finish` control tool. Argument models
  reject unknown fields; schemas are hand-written so their tokens are deliberate (under 3,000
  characters for all eight, enforced by a test that also keeps them in sync with the models).
- `warden/tools/fake.py`: an in-memory repo (files, pushed branches, PRs, comments) and a
  `run_tests` that passes when files contain expected text. Push, PR and comment need an
  idempotency key; every attempt is recorded, the effect is applied once per key.
- `warden/agent/loop.py`: `agent_workflow`. Per turn: check the token cap, call the LLM, run each
  tool call as a DBOS step, feed results back. Ends as `succeeded`, `failed: <reason>` (step cap,
  LLM error, agent gave up), or `budget_exhausted`; `blocked` arrives with the gate in 2.2. Limits
  are resolved once in the first step so a config change cannot alter a running job.
- Audit: one row per attempted tool call, including unknown tools and bad arguments. New nullable
  unique `audit_log.call_key` (migration 0004) uses the same key as the tool's idempotency key, so a
  re-run step never writes a second row.

**Why two layers of protection.** A finished DBOS step is replayed from its checkpoint, never re-run.
The gap is a crash after the tool ran but before the checkpoint was written: then the step does run
again. The idempotency key covers exactly that gap (the backend returns the first result), and the
same key keeps the audit log exactly-once. The chaos test in 2.4 will try to hit that gap on purpose.

**Proof.** 83 tests pass (23 new), ruff and pyright strict clean. The scripted test reads a file,
fixes `_.pluck`, runs tests, pushes `warden/lodash-pluck`, opens PR #1 and finishes; the audit log
shows six rows in order; starting the same job ID again returns the recorded result with no new LLM
calls, effects or audit rows. Other tests cover recovery from bad tool calls, the nudge after a text
reply, the step cap, the token cap stopping before the call that would overspend, and LLM failure.

**What broke.** The old hello kill/restart test started timing out, but only when the new agent tests
ran first. The shared in-process DBOS fixture was session-scoped, so the pytest process kept a live
DBOS ("warden", same version, same default executor ID) while the test's uvicorn subprocess was
killed and restarted against the same database, and the restarted job never finished. Before, the
only in-process DBOS test sorted after the hello test, which hid the problem. Module scope fixed it.
Production runs a single process, but the chaos harness (2.4) will start and kill processes, so the
exact mechanism gets pinned down there.

**Minor choices.** `finish` is the only way to succeed, so a text-only reply gets one nudge instead of
ending the job. Tool output is cut at 4,000 characters (config) before it goes back to the model.
Search returns at most 20 matches. Azure usage re-checked: still no rows (student subscription).
