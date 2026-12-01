"""Settings loaded from the environment.

All provider limits (RPM, TPM, RPD, TPD) will live here and nowhere else.
"""

from functools import lru_cache
from typing import Literal

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    # Repo-root .env first, then api/.env (later files win). Real env vars beat both.
    model_config = SettingsConfigDict(env_file=("../.env", ".env"), extra="ignore")

    warden_env: Literal["dev", "test", "prod"] = "dev"
    log_level: str = "INFO"
    database_url: str = "postgresql://warden:warden@localhost:5432/warden"

    # DBOS only recovers workflows whose application version matches the running code (D-16).
    # Pinned so deploys do not strand in-flight jobs. Bump ONLY for breaking workflow changes
    # (steps reordered, added or removed in an existing workflow); see docs/runbook.md.
    workflow_version: str = "1"

    # Hello workflow: durable sleep between steps 2 and 3. Tests shorten it.
    hello_sleep_seconds: float = 120.0
    # Test-only: if set, each hello step appends "<job_id> <step>" to this file.
    hello_marker_file: str | None = None

    @property
    def sqlalchemy_url(self) -> str:
        """DATABASE_URL rewritten for SQLAlchemy's psycopg 3 driver.

        Heroku and Neon hand out postgres:// or postgresql:// URLs; SQLAlchemy needs the driver.
        """
        url = self.database_url
        for prefix in ("postgres://", "postgresql://"):
            if url.startswith(prefix):
                return "postgresql+psycopg://" + url[len(prefix) :]
        return url

    @property
    def dbos_database_url(self) -> str:
        """DATABASE_URL in the plain postgresql:// form DBOS expects."""
        url = self.database_url
        if url.startswith("postgres://"):
            return "postgresql://" + url[len("postgres://") :]
        return url


@lru_cache
def get_settings() -> Settings:
    return Settings()
