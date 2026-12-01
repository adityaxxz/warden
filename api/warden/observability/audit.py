"""Audit log writer: one append-only row per attempted action (D-08: lives in Postgres)."""

import hashlib
import json
from collections.abc import Mapping
from typing import Literal

from sqlalchemy import select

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
) -> int:
    """Append one audit row and return its id."""
    row = AuditLog(
        job_id=job_id,
        step=step,
        actor=actor,
        action=action,
        args_hash=args_hash(args),
        decision=decision,
        rule_id=rule_id,
        result=result,
    )
    with new_session() as s, s.begin():
        s.add(row)
        s.flush()
        return row.id


def list_audit(job_id: str) -> list[AuditLog]:
    with new_session() as s:
        stmt = select(AuditLog).where(AuditLog.job_id == job_id).order_by(AuditLog.id)
        return list(s.scalars(stmt))
