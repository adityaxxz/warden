"""Approvals (D-25). A decision updates the row first (atomically, pending only), then a DBOS
message wakes the job; the job reads the row, so a lost wake-up costs time, never correctness."""

import json
from collections.abc import Mapping, Sequence
from datetime import timedelta
from typing import Literal

from sqlalchemy import select, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.sql import func

from warden.db.models import Approval
from warden.db.session import new_session

Verdict = Literal["approved", "rejected"]
_TEXT_CAP = 2_000


def request_json(args: Mapping[str, object]) -> str:
    """The call's arguments for a reviewer, long strings cut so the row stays small."""
    cut = {
        k: (v[:_TEXT_CAP] + "...") if isinstance(v, str) and len(v) > _TEXT_CAP else v
        for k, v in args.items()
    }
    return json.dumps(cut, sort_keys=True)


def summarize(tool: str, args: Mapping[str, object], files: Sequence[str]) -> str:
    """One line for the inbox and the PR comment: what would happen, to which files."""
    target = next(
        (str(args[k]) for k in ("branch", "path", "title") if isinstance(args.get(k), str)), ""
    )
    head = f"{tool} {target}".strip()
    if not files:
        return head
    shown = ", ".join(files[:5]) + (f" and {len(files) - 5} more" if len(files) > 5 else "")
    return f"{head}: {len(files)} file{'s' if len(files) != 1 else ''} changed ({shown})"[:500]


def open_approval(
    *,
    call_key: str,
    job_id: str,
    tool: str,
    rule_id: str,
    reason: str,
    request: str,
    summary: str = "",
    timeout_s: int = 0,
) -> None:
    stmt = insert(Approval).values(
        call_key=call_key,
        job_id=job_id,
        tool=tool,
        rule_id=rule_id,
        reason=reason,
        request=request,
        status="pending",
        summary=summary,
        # Silence counts as a rejection after this (D-25 amendment: 24 hours by default).
        expires_at=func.now() + timedelta(seconds=timeout_s) if timeout_s > 0 else None,
    )
    with new_session() as s, s.begin():
        s.execute(stmt.on_conflict_do_nothing(index_elements=[Approval.call_key]))


def decide(job_id: str, verdict: Verdict, *, by: str, note: str | None) -> Approval | None:
    """Resolve the job's pending approval; None if it has none (already decided or expired)."""
    with new_session() as s, s.begin():
        row = s.execute(
            update(Approval)
            .where(Approval.job_id == job_id, Approval.status == "pending")
            .values(status=verdict, decided_by=by[:100], note=note, decided_at=func.now())
            .returning(Approval)
        ).scalar_one_or_none()
        if row is not None:
            s.expunge(row)
        return row


def settle(call_key: str) -> Approval:
    """After the wait: expire the approval if nobody decided, then return the final row."""
    with new_session() as s, s.begin():
        s.execute(
            update(Approval)
            .where(Approval.call_key == call_key, Approval.status == "pending")
            .values(status="expired", decided_at=func.now())
        )
        row = s.get_one(Approval, call_key)
        s.expunge(row)
        return row


def pending(job_id: str | None = None) -> list[Approval]:
    stmt = select(Approval).where(Approval.status == "pending").order_by(Approval.created_at)
    if job_id is not None:
        stmt = stmt.where(Approval.job_id == job_id)
    with new_session() as s:
        rows = list(s.scalars(stmt))
        for r in rows:
            s.expunge(r)
        return rows


def for_job(job_id: str) -> list[Approval]:
    with new_session() as s:
        rows = list(
            s.scalars(
                select(Approval).where(Approval.job_id == job_id).order_by(Approval.created_at)
            )
        )
        for r in rows:
            s.expunge(r)
        return rows
