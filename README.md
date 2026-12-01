# Warden

An open-source, durable, policy-enforced runtime for long-running AI agents, shipped with an
upgrade agent that fixes breaking changes in Renovate major-version PRs on npm/TypeScript repos.

> Status: early scaffold (Phase 1). See [docs/BUILD_PLAN.md](docs/BUILD_PLAN.md).

## Why
_TBD (end of Phase 1)._ Rules given early to long-running agents get lost after context
compaction, in-flight work is lost on restarts, and retried agents can act twice.

## How it works
_TBD (end of Phase 3)._

## Results
_TBD (Phase 4)._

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
then `curl localhost:8000/jobs/<job_id>` to see status and step history.

## Deploy
`main` deploys to Heroku automatically after CI passes. See [docs/runbook.md](docs/runbook.md).

## Repo layout
- `api/`: Python backend (FastAPI + DBOS)
- `dashboard/`: Next.js dashboard
- `evals/`: eval scenarios, conditions, runner, reports
- `demo-repos/`: demo TypeScript repos with planted breaking changes
- `docs/`: build plan, decisions, journal, architecture, runbook

## Related work
_TBD (Phase 4)._

## License
MIT
