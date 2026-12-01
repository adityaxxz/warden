"""Shared in-process DBOS runtime for integration tests (real Postgres, FakeLLM, fake tools)."""

import os
from collections.abc import Iterator

import pytest
from dbos import DBOS, DBOSConfig

from warden.agent import loop as _agent_loop  # noqa: F401  # pyright: ignore[reportUnusedImport]  (registers agent workflows)
from warden.config import get_settings
from warden.llm import queue as llm_queue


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
    except Exception as exc:  # Postgres not reachable
        DBOS.destroy()
        pytest.skip(f"DBOS could not launch: {exc!r}")
    yield
    DBOS.destroy()
