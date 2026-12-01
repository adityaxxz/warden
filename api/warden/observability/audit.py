"""Audit log writer: one append-only row per attempted action (D-08: lives in Postgres)."""

import hashlib
import json
from collections.abc import Mapping
from typing import Literal

from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert

from warden.db.models import AuditLog
from warden.db.session import new_session

Actor = Literal["agent", "human", "system"]
Decision = Literal["allow", "ask", "deny"]


def args_hash(args: Mapping[str, object]) -> str:
    """Stable sha256 of tool arguments: same args, same hash, regardless of key order."""
    canonical = json.dumps(args, sort_keys=True, separators=(",", ":"), default=str)
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def write_audit(
    *,
    job_id: str,
    step: int,
    actor: Actor,
    action: str,
    args: Mapping[str, object],
    decision: Decision | None = None,
    rule_id: str | None = None,
    result: str | None = None,
    call_key: str | None = None,
) -> int:
    """Append one audit row and return its id.

    With a `call_key`, the write is idempotent: if a row with that key exists (the step re-ran
    after a crash), nothing is written and the existing row's id is returned.
    """
    values = {
        "job_id": job_id,
        "step": step,
        "actor": actor,
        "action": action[:64],
        "args_hash": args_hash(args),
        "decision": decision,
        "rule_id": rule_id,
        "result": result,
        "call_key": call_key,
    }
    with new_session() as s, s.begin():
        stmt = insert(AuditLog).values(**values)
        if call_key is not None:
            stmt = stmt.on_conflict_do_nothing(index_elements=[AuditLog.call_key])
        new_id = s.scalar(stmt.returning(AuditLog.id))
        if new_id is not None:
            return new_id
        existing = s.scalar(select(AuditLog.id).where(AuditLog.call_key == call_key))
        if existing is None:  # pragma: no cover - conflict implies the row exists
            raise RuntimeError(f"audit row for {call_key} vanished")
        return existing


def list_audit(job_id: str) -> list[AuditLog]:
    with new_session() as s:
        stmt = select(AuditLog).where(AuditLog.job_id == job_id).order_by(AuditLog.id)
        return list(s.scalars(stmt))
