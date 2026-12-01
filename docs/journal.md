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
