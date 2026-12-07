"""Keep installations and repos in sync with GitHub's `installation` and
`installation_repositories` webhooks (Checkpoint 3.5).

Deleting the app starts a durable cleanup: the installation's repos go, and so does every Warden
record of their upgrade jobs (job row, audit log, written files, sandbox sessions, pushes,
approvals). The installation row goes last, so a crash midway leaves the cleanup to resume.
"""

from collections.abc import Callable
from typing import Any

from dbos import DBOS
from sqlalchemy import delete, func, select

from warden.accounts import store
from warden.db.models import (
    Approval,
    AuditLog,
    Job,
    PushedCommit,
    SandboxSession,
    UpgradeJob,
    WorkspaceFile,
)
from warden.db.session import new_session

INSTALL_EVENTS = frozenset({"installation", "installation_repositories"})


def _upsert(installation: dict[str, Any], suspended: bool | None = None) -> int:
    owner: dict[str, Any] = dict(installation.get("account") or {})
    iid = int(installation["id"])
    store.upsert_installation(
        iid,
        str(owner.get("login", "")),
        str(owner.get("type", "User")),
        installation.get("suspended_at") is not None if suspended is None else suspended,
    )
    return iid


def apply_event(
    event: str,
    payload: dict[str, Any],
    enable: frozenset[str],
    cleanup: Callable[[int], None],
) -> dict[str, Any]:
    action = str(payload.get("action", ""))
    installation: dict[str, Any] = dict(payload.get("installation") or {})
    if "id" not in installation:
        return {"result": "ignored", "why": f"{event}.{action} without an installation"}
    iid = int(installation["id"])
    if event == "installation":
        if action == "deleted":
            cleanup(iid)
            return {"result": "installation_cleanup_started", "installation": iid}
        if action in ("suspend", "unsuspend"):
            _upsert(installation, suspended=action == "suspend")
            return {"result": f"installation_{action}ed", "installation": iid}
        _upsert(installation)
        if action == "created":
            store.add_repos(iid, list(payload.get("repositories") or []), enable)
        return {"result": "installation_synced", "installation": iid, "action": action}
    _upsert(installation)
    added: list[dict[str, Any]] = list(payload.get("repositories_added") or [])
    gone: list[dict[str, Any]] = list(payload.get("repositories_removed") or [])
    removed = [int(r["id"]) for r in gone]
    store.add_repos(iid, added, enable)
    store.remove_repos(iid, removed)
    return {
        "result": "repos_synced",
        "installation": iid,
        "added": len(added),
        "removed": len(removed),
    }


# --- durable cleanup after the app is uninstalled ---------------------------------------------


@DBOS.step()
def delete_job_data_step(installation_id: int) -> int:
    names = [n.lower() for n in store.installation_repo_names(installation_id)]
    if not names:
        return 0
    with new_session() as s, s.begin():
        ids = list(
            s.scalars(select(UpgradeJob.job_id).where(func.lower(UpgradeJob.repo).in_(names))).all()
        )
        for model in (AuditLog, WorkspaceFile, SandboxSession, PushedCommit, Approval):
            s.execute(delete(model).where(model.job_id.in_(ids)))
        s.execute(delete(UpgradeJob).where(UpgradeJob.job_id.in_(ids)))
        s.execute(delete(Job).where(Job.id.in_(ids)))
    return len(ids)


@DBOS.step()
def delete_installation_step(installation_id: int) -> None:
    store.delete_installation(installation_id)  # repos and account links cascade


@DBOS.workflow()
def installation_cleanup_workflow(installation_id: int) -> dict[str, int]:
    jobs = delete_job_data_step(installation_id)
    delete_installation_step(installation_id)
    return {"installation": installation_id, "jobs_removed": jobs}


def cleanup_workflow_id(installation_id: int) -> str:
    return f"uninstall-{installation_id}"
