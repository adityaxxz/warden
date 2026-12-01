"""Shared pytest setup.

Tests must never touch the production database. The repo-root .env may point DATABASE_URL at
Neon, so tests override it here (environment variables take precedence over .env files) with
TEST_DATABASE_URL, which defaults to the local docker-compose Postgres.
"""

import os

os.environ["DATABASE_URL"] = os.environ.get(
    "TEST_DATABASE_URL", "postgresql://warden:warden@localhost:5432/warden"
)
os.environ["WARDEN_ENV"] = "test"
