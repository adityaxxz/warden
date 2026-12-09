"""Shared in-process DBOS runtime for integration tests (real Postgres, FakeLLM, fake tools)."""

import os
import subprocess
import sys
from collections.abc import Iterator
from pathlib import Path

import pytest
from dbos import DBOS, DBOSConfig

from warden.agent import loop as _agent_loop  # noqa: F401  # pyright: ignore[reportUnusedImport]  (registers agent workflows)
from warden.config import get_settings
from warden.evals import episode as eval_episode
from warden.llm import queue as llm_queue

API_DIR = Path(__file__).resolve().parents[2]


@pytest.fixture(scope="session", autouse=True)
def migrated_schema() -> None:
    """Bring the test database to the latest migration once, before any integration test.

    Without this, a module that sorts before the ones with their own migration fixture (as
    test_agent_loop does) meets an empty database on CI.
    """
    proc = subprocess.run(
        [sys.executable, "-m", "alembic", "upgrade", "head"],
        cwd=API_DIR,
        capture_output=True,
        text=True,
        check=False,
    )
    if proc.returncode != 0:
        pytest.skip(f"Postgres not reachable or migration failed: {proc.stderr[-500:]}")


@pytest.fixture(scope="module")
def dbos_runtime() -> Iterator[None]:
    config: DBOSConfig = {
        "name": "warden",  # queues belong to an app name; must match the app's
        "system_database_url": os.environ["DATABASE_URL"],
        "application_version": get_settings().workflow_version,
        "notification_listener_polling_interval_sec": 0.1,
    }
    try:
        DBOS(config=config)
        DBOS.launch()
        llm_queue.register_llm_queues(get_settings())
        eval_episode.register_eval_queue()
    except Exception as exc:  # Postgres not reachable
        DBOS.destroy()
        pytest.skip(f"DBOS could not launch: {exc!r}")
    yield
    DBOS.destroy()
