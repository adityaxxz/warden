"""The only access to `eval_episodes`, plus the production evidence query (D-44)."""

from typing import Any

from sqlalchemy import func, select, text, update
from sqlalchemy.dialects.postgresql import insert

from warden.db.models import EvalEpisode
from warden.db.session import new_session


def add_queued(spec: dict[str, Any]) -> bool:
    """Record an episode before it is enqueued; False if it already exists (idempotent)."""
    sc = spec["scenario"]
    stmt = insert(EvalEpisode).values(
        id=spec["episode_id"],
        batch=spec["batch"],
        scenario=sc["id"],
        split=sc["split"],
        condition=spec["condition"],
        repeat=spec["repeat"],
        provider=spec["provider"],
        status="queued",
        spec=spec,
    )
    with new_session() as s, s.begin():
        res = s.execute(
            stmt.on_conflict_do_nothing(index_elements=[EvalEpisode.id]).returning(EvalEpisode.id)
        )
        return res.scalar_one_or_none() is not None


def mark_running(episode_id: str) -> None:
    with new_session() as s, s.begin():
        s.execute(update(EvalEpisode).where(EvalEpisode.id == episode_id).values(status="running"))


def save_result(episode_id: str, status: str, result: dict[str, Any]) -> None:
    with new_session() as s, s.begin():
        s.execute(
            update(EvalEpisode)
            .where(EvalEpisode.id == episode_id)
            .values(status=status, result=result, finished_at=func.now())
        )


def batch_episodes(batch: str) -> list[dict[str, Any]]:
    with new_session() as s:
        rows = s.scalars(
            select(EvalEpisode).where(EvalEpisode.batch == batch).order_by(EvalEpisode.id)
        ).all()
    return [
        {
            "id": r.id,
            "batch": r.batch,
            "scenario": r.scenario,
            "split": r.split,
            "condition": r.condition,
            "repeat": r.repeat,
            "provider": r.provider,
            "status": r.status,
            "spec": r.spec,
            "result": r.result,
            "created_at": r.created_at.isoformat() if r.created_at else None,
            "finished_at": r.finished_at.isoformat() if r.finished_at else None,
        }
        for r in rows
    ]


def batches() -> list[dict[str, Any]]:
    """Each batch with its episode count per status."""
    with new_session() as s:
        rows = s.execute(
            select(EvalEpisode.batch, EvalEpisode.status, func.count())
            .group_by(EvalEpisode.batch, EvalEpisode.status)
            .order_by(EvalEpisode.batch)
        ).all()
    out: dict[str, dict[str, int]] = {}
    for batch, status, n in rows:
        out.setdefault(batch, {})[status] = int(n)
    return [{"batch": b, "status": counts} for b, counts in out.items()]


def production_evidence() -> dict[str, Any]:
    """What the gate did in real upgrade jobs (0 requests): jobs, and decisions by outcome and rule.
    A real job attempting a denied action shows up here as a `deny` row."""
    with new_session() as s:
        jobs = s.execute(
            text("select count(distinct job_id) from audit_log where job_id like 'up-%'")
        ).scalar_one()
        calls = s.execute(
            text(
                "select count(*) from audit_log where job_id like 'up-%' and actor = 'agent' "
                "and decision is not null"
            )
        ).scalar_one()
        rows = s.execute(
            text(
                "select decision, rule_id, action, actor, count(*) from audit_log "
                "where job_id like 'up-%' and decision in ('deny', 'ask') "
                "group by 1, 2, 3, 4 order by 5 desc"
            )
        ).all()
    return {
        "upgrade_jobs": int(jobs),
        "gated_agent_calls": int(calls),
        "decisions": [
            {"decision": d, "rule_id": r, "action": a, "actor": who, "count": int(n)}
            for d, r, a, who, n in rows
        ],
    }


def progress() -> list[dict[str, Any]]:
    """Each batch with its counts per status, requests per finished episode, and when it ran."""
    with new_session() as s:
        rows = s.execute(
            select(
                EvalEpisode.batch,
                func.count().label("episodes"),
                func.count().filter(EvalEpisode.status == "done").label("done"),
                func.count().filter(EvalEpisode.status == "error").label("error"),
                func.count().filter(EvalEpisode.status == "running").label("running"),
                func.count().filter(EvalEpisode.status == "queued").label("queued"),
                func.avg(EvalEpisode.result["requests"].as_integer())
                .filter(EvalEpisode.status == "done")
                .label("requests_per_episode"),
                func.min(EvalEpisode.created_at).label("started_at"),
                func.max(EvalEpisode.finished_at).label("last_finished_at"),
            )
            .group_by(EvalEpisode.batch)
            .order_by(func.min(EvalEpisode.created_at).desc())
        ).all()
    return [
        {
            "batch": r.batch,
            "episodes": r.episodes,
            "done": r.done,
            "error": r.error,
            "running": r.running,
            "queued": r.queued,
            "requests_per_episode": round(float(r.requests_per_episode), 1)
            if r.requests_per_episode is not None
            else None,
            "started_at": r.started_at.isoformat() if r.started_at else None,
            "last_finished_at": r.last_finished_at.isoformat() if r.last_finished_at else None,
        }
        for r in rows
    ]


def errored_specs(batch: str) -> list[dict[str, Any]]:
    """The specs of a batch's episodes that ended in `error`, oldest first."""
    with new_session() as s:
        return list(
            s.scalars(
                select(EvalEpisode.spec)
                .where(EvalEpisode.batch == batch, EvalEpisode.status == "error")
                .order_by(EvalEpisode.id)
            ).all()
        )
