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
