"""Kill the server during the durable sleep, restart it, and check each step ran exactly once.

Needs local Postgres (docker compose up -d). Runs uvicorn as a real subprocess so the kill is a
real process death, not a simulated one.
"""

import os
import socket
import subprocess
import sys
import time
from collections import Counter
from collections.abc import Iterator
from pathlib import Path

import httpx
import pytest

pytestmark = pytest.mark.integration

API_DIR = Path(__file__).resolve().parents[2]
SLEEP_SECONDS = 8


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


def _markers(path: Path, job_id: str) -> Counter[str]:
    if not path.exists():
        return Counter()
    lines = path.read_text(encoding="utf-8").splitlines()
    return Counter(step for jid, step in (ln.split() for ln in lines) if jid == job_id)


def _wait_until(predicate: object, timeout: float, what: str) -> None:
    assert callable(predicate)
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return
        time.sleep(0.25)
    raise AssertionError(f"timed out waiting for {what}")


class Server:
    def __init__(self, env: dict[str, str], port: int, log_path: Path) -> None:
        self.env, self.port, self.log_path = env, port, log_path
        self.proc: subprocess.Popen[bytes] | None = None
        self.url = f"http://127.0.0.1:{port}"

    def start(self) -> None:
        log = self.log_path.open("ab")
        self.proc = subprocess.Popen(  # noqa: S603
            [sys.executable, "-m", "uvicorn", "warden.main:app", "--port", str(self.port)],
            cwd=API_DIR,
            env=self.env,
            stdout=log,
            stderr=subprocess.STDOUT,
        )

        def healthy() -> bool:
            try:
                return httpx.get(f"{self.url}/health", timeout=1).status_code == 200
            except httpx.HTTPError:
                return False

        _wait_until(healthy, 60, "server health")

    def kill(self) -> None:
        assert self.proc is not None
        self.proc.kill()  # SIGKILL / TerminateProcess: no graceful shutdown
        self.proc.wait(timeout=10)


@pytest.fixture
def server(tmp_path: Path) -> Iterator[tuple[Server, Path]]:
    marker = tmp_path / "markers.txt"
    env = {
        **os.environ,
        "HELLO_SLEEP_SECONDS": str(SLEEP_SECONDS),
        "HELLO_MARKER_FILE": str(marker),
    }
    migrate = subprocess.run(
        [sys.executable, "-m", "alembic", "upgrade", "head"],
        cwd=API_DIR,
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    if migrate.returncode != 0:
        pytest.skip(f"Postgres not reachable or migration failed: {migrate.stderr[-500:]}")
    srv = Server(env, _free_port(), tmp_path / "server.log")
    yield srv, marker
    if srv.proc is not None and srv.proc.poll() is None:
        srv.kill()


def test_job_survives_kill_during_durable_sleep(server: tuple[Server, Path]) -> None:
    srv, marker = server
    srv.start()

    resp = httpx.post(f"{srv.url}/jobs", json={"kind": "hello"}, timeout=10)
    assert resp.status_code == 202
    job_id = resp.json()["job_id"]

    _wait_until(lambda: _markers(marker, job_id)["step_two"] == 1, 30, "step_two")
    time.sleep(1)  # now inside the durable sleep
    assert _markers(marker, job_id)["step_three"] == 0
    srv.kill()

    srv.start()  # DBOS.launch() recovers the pending workflow

    def finished() -> bool:
        body = httpx.get(f"{srv.url}/jobs/{job_id}", timeout=5).json()
        return body["status"] in {"succeeded", "failed"}

    _wait_until(finished, SLEEP_SECONDS + 60, "job to finish after restart")

    body = httpx.get(f"{srv.url}/jobs/{job_id}", timeout=5).json()
    assert body["status"] == "succeeded", body
    assert body["finished_at"] is not None
    assert _markers(marker, job_id) == Counter(step_one=1, step_two=1, step_three=1)

    step_names = [s["name"] for s in body["steps"]]
    for name in ("register_job", "step_one", "step_two", "step_three", "finish_job"):
        assert name in step_names, step_names
