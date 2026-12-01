# Runbook

First draft (Checkpoint 1.3). Grows each phase; finalized in 4.5.

## Production layout
- **App:** Heroku `warden-api`, one Eco dyno (`web`), stack heroku-24, us region.
- **Build:** buildpacks in order: `lstoll/heroku-buildpack-monorepo` (`APP_BASE=api`), then
  `heroku/python` (installs from `api/uv.lock`, Python from `api/.python-version`).
- **Release phase:** `alembic upgrade head` runs before each new release goes live. A failed
  migration aborts the release and the old one keeps serving.
- **Database:** Neon project `warden`, **direct** (non-pooled) connection string. DBOS needs
  `LISTEN/NOTIFY`, which Neon's PgBouncer pooler does not support.
- **Deploy:** push to `main`, then CI passes, then `deploy.yml` pushes to Heroku and checks `/health`.

## Config vars (names only)
`DATABASE_URL`, `WARDEN_ENV=prod`, `LOG_LEVEL`, `WORKFLOW_VERSION`, `APP_BASE=api`.
Secrets are set with `heroku config:set` by the developer, never committed.

## Workflow versioning (D-16)
DBOS only recovers workflows whose application version equals `WORKFLOW_VERSION`.
- **Safe without a bump:** changing code inside a step, logging, new workflows, new API routes.
- **Needs a bump:** adding, removing or reordering steps (or sleeps, events, child workflows) in an
  existing workflow. Old in-flight runs would replay against the wrong step sequence.
- **Before bumping:** wait for in-flight runs of the changed workflow to finish (or cancel them),
  because runs on the old version will not be recovered by the new code.

## Eco dyno sleep
Eco dynos sleep after 30 minutes without web traffic. While asleep, nothing runs: a durable sleep
or wait that expires during that time resumes on the next request that wakes the dyno. This is
fine for v1 (approvals and webhooks are themselves requests). Do **not** add uptime pingers: they
burn dyno hours and keep Neon compute awake.

## LLM quota (Checkpoint 1.4)
- Every LLM call is the `llm_call` DBOS workflow: plan (ledger reserves the estimate) → call on the
  provider's rate-limited queue (`llm_gemini` 14/min, `llm_groq` 29/min) → settle real usage.
- **No budget left:** the workflow durably sleeps until the reset (`llm budget wait` log line with
  `until` and `reason`). Nothing is lost; it resumes by itself (or on the next request if the Eco
  dyno was asleep).
- **Check usage:** `GET /budget`. Shows per provider: today's requests/tokens, per-pool reservations
  (demo, eval_dev), per-minute usage, `blocked_until` and Groq's last rate-limit headers.
- **Gemini daily quota exhausted:** resets at midnight Pacific. Demo jobs fall back to Groq only
  for calls estimated under 7K tokens (D-15); larger calls wait. Evals never fall back.
- **Groq:** its daily request quota is a rolling bucket (1 request back every 86.4 s); the ledger
  counts per UTC day, which is more conservative. A request estimated over 8K tokens is refused
  locally (`RequestTooLarge`) and never sent.
- **Provider 429:** recorded as `blocked_until` in `llm_provider_state`; routing waits or falls back.
- **Clear a stale block (rare):** `UPDATE llm_provider_state SET blocked_until = NULL WHERE provider = 'gemini';`
- **Limits changed by a provider:** edit only `api/warden/config.py` (or override via env var).
- **Cassettes:** written to `evals/cassettes/<provider>/<hash>.json`. On Heroku the filesystem is
  ephemeral, so production cassettes are lost on restart; storage decided in D-13.

## Common operations
- Logs: `heroku logs --tail -a warden-api` (JSON lines; filter by `job_id`).
- Restart: `heroku ps:restart -a warden-api` (in-flight workflows resume on boot).
- Migration state: `heroku run -a warden-api "alembic current"`.
- Roll back a release: `heroku releases -a warden-api`, then `heroku rollback vNN -a warden-api`.
  Migrations are not rolled back automatically.

## Local development safety
pytest always uses `TEST_DATABASE_URL` (default: local docker Postgres), never `DATABASE_URL`.
Plain commands (`alembic`, `uvicorn`) use `DATABASE_URL` from `.env`. If that points at Neon, they
act on production. Prefer a local URL in `.env` and keep the Neon URL in Heroku config only.
