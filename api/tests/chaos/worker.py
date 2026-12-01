"""Chaos worker: a real process running Warden's agent workflows under DBOS, to be killed.

    python -m tests.chaos.worker --store <sqlite> [--start <job_id> ...]

It uses its own DBOS application version, so DBOS recovery hands it only chaos workflows (DBOS 3.7
re-enqueues recovered workflows on an internal queue that any live process of the same app and
version may take; sharing a version with another process is what broke the 2.1 hello test).
"""

import argparse
import os
import time
from pathlib import Path

from dbos import DBOS, DBOSConfig, SetWorkflowID

from tests.chaos.scenario import TASK, respond
from tests.chaos.store import ChaosStore, DurableRepo
from warden.agent.loop import agent_workflow
from warden.config import get_settings
from warden.llm import queue as llm_queue
from warden.llm.budget import ProviderLimits
from warden.llm.fake import FakeLLM
from warden.llm.ledger import InMemoryLedger
from warden.llm.router import LLMRouter
from warden.llm.runtime import set_router
from warden.observability.logging import configure_logging
from warden.tools.base import set_backend_factory

CHAOS_APP_VERSION = "chaos"


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--store", type=Path, required=True)
    parser.add_argument("--start", action="append", default=[])
    parser.add_argument("--ignore-idempotency", action="store_true", help="negative control")
    args = parser.parse_args()
    ignore: bool = args.ignore_idempotency

    configure_logging("WARNING")
    limits = {
        "fake": ProviderLimits(
            provider="fake", rpm=10_000, rpd=100_000, pool_daily_requests={"eval_dev": 100_000}
        )
    }
    set_router(LLMRouter({"fake": FakeLLM(respond, name="fake")}, InMemoryLedger(limits)))
    store = ChaosStore(args.store)
    set_backend_factory(lambda job_id: DurableRepo(store, job_id, ignore_idempotency=ignore))

    config: DBOSConfig = {
        "name": "warden",
        "system_database_url": os.environ["DATABASE_URL"],
        "application_version": CHAOS_APP_VERSION,
        "notification_listener_polling_interval_sec": 0.1,
        "log_level": "WARNING",
    }
    DBOS(config=config)
    DBOS.launch()  # recovers this version's unfinished workflows
    llm_queue.register_llm_queues(get_settings())
    for job_id in args.start:
        with SetWorkflowID(job_id):
            DBOS.start_workflow(agent_workflow, TASK.model_dump(mode="json"))
    print("chaos worker ready", flush=True)
    while True:
        time.sleep(1)


if __name__ == "__main__":
    main()
