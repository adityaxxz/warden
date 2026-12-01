"""Hello workflow: 3 steps with a durable sleep between steps 2 and 3.

Proves the "diary": if the process dies during the sleep, recovery skips steps 1 and 2 and
finishes the remaining sleep and step 3.
"""

import logging
from pathlib import Path

from dbos import DBOS

from warden.config import get_settings
from warden.db.jobs import record_job_finished, record_job_started

log = logging.getLogger(__name__)


def _side_effect(step: str) -> None:
    """Stand-in for a real side effect; tests count these markers."""
    log.info("hello step ran", extra={"step": step})
    marker = get_settings().hello_marker_file
    if marker:
        with Path(marker).open("a", encoding="utf-8") as f:
            f.write(f"{DBOS.workflow_id} {step}\n")


@DBOS.step()
def register_job() -> None:
    record_job_started(DBOS.workflow_id or "", "hello")


@DBOS.step()
def step_one() -> None:
    _side_effect("step_one")


@DBOS.step()
def step_two() -> None:
    _side_effect("step_two")


@DBOS.step()
def step_three() -> None:
    _side_effect("step_three")


@DBOS.step()
def finish_job(status: str, error: str | None) -> None:
    record_job_finished(DBOS.workflow_id or "", status, error)


@DBOS.workflow()
def hello_workflow() -> str:
    register_job()
    try:
        step_one()
        step_two()
        seconds = get_settings().hello_sleep_seconds
        log.info("durable sleep started", extra={"seconds": seconds})
        DBOS.sleep(seconds)
        step_three()
    except Exception as exc:
        finish_job("failed", repr(exc))
        raise
    finish_job("succeeded", None)
    return "done"
