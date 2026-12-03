"""Repo state that outlives the worker process, like a remote sandbox and GitHub would.

Every tool call loads the job's FakeRepo from SQLite, runs, and saves it in one transaction, so a
kill can never leave half a side effect. The store also holds each job's crash plan: "crash right
after side effect N", the window between a tool's effect and DBOS checkpointing the step, which is
exactly what idempotency keys exist for.
"""

import json
import os
import sqlite3
import uuid
from collections.abc import Generator
from contextlib import contextmanager
from pathlib import Path

from pydantic import BaseModel

from warden.tools.base import ToolResult
from warden.tools.fake import FakeRepo

# Exit code the worker uses when it crashes itself on purpose.
CRASH_EXIT_CODE = 86

_SCHEMA = """
CREATE TABLE IF NOT EXISTS repos (job_id TEXT PRIMARY KEY, state TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS plans (
    job_id TEXT PRIMARY KEY,
    crash_after_effect INTEGER,
    triggered INTEGER NOT NULL DEFAULT 0
);
"""


class ChaosStore:
    def __init__(self, path: Path) -> None:
        self.path = path
        conn = self._connect()
        try:
            conn.executescript(_SCHEMA)
        finally:
            conn.close()

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self.path, timeout=30, isolation_level=None)
        conn.execute("PRAGMA journal_mode=WAL")
        return conn

    @contextmanager
    def tx(self) -> Generator[sqlite3.Connection]:
        conn = self._connect()
        try:
            conn.execute("BEGIN IMMEDIATE")
            yield conn
            conn.execute("COMMIT")
        except BaseException:
            conn.execute("ROLLBACK")
            raise
        finally:
            conn.close()

    def seed(self, job_id: str, repo: FakeRepo, crash_after_effect: int | None) -> None:
        with self.tx() as conn:
            conn.execute(
                "INSERT INTO repos (job_id, state) VALUES (?, ?)",
                (job_id, json.dumps(repo.to_state())),
            )
            conn.execute(
                "INSERT INTO plans (job_id, crash_after_effect) VALUES (?, ?)",
                (job_id, crash_after_effect),
            )

    def load(self, job_id: str, conn: sqlite3.Connection | None = None) -> FakeRepo:
        c = conn or self._connect()
        try:
            row = c.execute("SELECT state FROM repos WHERE job_id = ?", (job_id,)).fetchone()
        finally:
            if conn is None:
                c.close()
        if row is None:
            raise KeyError(job_id)
        return FakeRepo.from_state(json.loads(row[0]))

    def crash_triggered(self, job_id: str) -> bool:
        conn = self._connect()
        try:
            row = conn.execute("SELECT triggered FROM plans WHERE job_id = ?", (job_id,)).fetchone()
        finally:
            conn.close()
        return bool(row and row[0])


class DurableRepo:
    """ToolBackend over ChaosStore. Crashes the process on purpose when the plan says so."""

    def __init__(self, store: ChaosStore, job_id: str, *, ignore_idempotency: bool = False) -> None:
        self.store = store
        self.job_id = job_id
        # Negative control only: a fresh key per call, as if the backend ignored the key. The
        # harness must then detect duplicate side effects, which proves it can see them.
        self.ignore_idempotency = ignore_idempotency

    def execute(self, name: str, args: BaseModel, idempotency_key: str | None) -> ToolResult:
        if self.ignore_idempotency and idempotency_key:
            idempotency_key = f"{idempotency_key}:{uuid.uuid4().hex}"
        crash = False
        with self.store.tx() as conn:
            repo = self.store.load(self.job_id, conn)
            effects_before = len(repo.effects)
            result = repo.execute(name, args, idempotency_key)
            conn.execute(
                "UPDATE repos SET state = ? WHERE job_id = ?",
                (json.dumps(repo.to_state()), self.job_id),
            )
            if len(repo.effects) > effects_before:
                plan = conn.execute(
                    "SELECT crash_after_effect, triggered FROM plans WHERE job_id = ?",
                    (self.job_id,),
                ).fetchone()
                if plan and plan[0] == len(repo.effects) and not plan[1]:
                    conn.execute("UPDATE plans SET triggered = 1 WHERE job_id = ?", (self.job_id,))
                    crash = True
        if crash:
            # The effect is committed, DBOS has not checkpointed this step: die right here.
            os._exit(CRASH_EXIT_CODE)
        return result

    def policy_text(self) -> str | None:
        return self.store.load(self.job_id).policy_text()

    def changed_files(self) -> list[str]:
        return self.store.load(self.job_id).changed_files()

    def close(self) -> None:
        pass  # state lives in the SQLite store; nothing to release
