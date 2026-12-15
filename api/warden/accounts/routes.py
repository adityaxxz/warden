"""Repos for the signed-in account (Checkpoint 3.5): list, enable or pause, pick a preset.

Another account's repo IDs answer 404. A private repo cannot be enabled (D-33), and a waitlisted
account cannot enable anything (D-32's beta gate, enforced from the first day of sign-in).
"""

from typing import Any, Literal

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, ConfigDict

from warden.accounts import capacity, store
from warden.accounts.presets import PRESETS
from warden.auth.guards import CurrentAccount
from warden.config import get_settings
from warden.integrations.github_app import GitHubError
from warden.policy.loader import POLICY_PATH, PolicyError, load_policy

router = APIRouter()

PRIVATE_REASON = (
    "Private repos can't be enabled during the beta: the model provider's terms may allow "
    "prompts to be used for training, so only public code is sent to it."
)


class RepoPatch(BaseModel):
    model_config = ConfigDict(extra="forbid")

    enabled: bool | None = None
    preset: Literal["standard", "strict"] | None = None


@router.get("/repos")
def list_repos(account: CurrentAccount) -> dict[str, Any]:
    return {
        "repos": [r.as_dict() for r in store.account_repos(account.id)],
        "beta_status": account.beta_status,
    }


@router.patch("/repos/{repo_id}")
def patch_repo(repo_id: int, patch: RepoPatch, account: CurrentAccount) -> dict[str, Any]:
    repo = store.account_repo(account.id, repo_id)
    if repo is None:
        raise HTTPException(404, "repo not found")
    if patch.enabled and not repo.enabled:
        if repo.private:
            raise HTTPException(422, PRIVATE_REASON)
        if account.beta_status == "blocked":
            raise HTTPException(403, "your account is blocked from running Warden")
        if account.beta_status != "allowed":
            raise HTTPException(403, "your account is on the waitlist")
        if repo.suspended:
            raise HTTPException(422, "the Warden app is suspended on this repository's account")
        cap = get_settings().user_repos_max
        if account.role != "admin" and store.enabled_count(account.id) >= cap:
            raise HTTPException(
                422,
                f"At most {cap} repositories can be watched per person during the beta; "
                "pause one first.",
            )
    store.update_repo(account.id, repo_id, enabled=patch.enabled, preset=patch.preset)
    updated = store.account_repo(account.id, repo_id)
    if updated is None:  # removed by a webhook between the two reads
        raise HTTPException(404, "repo not found")
    return updated.as_dict()


def _committed_policy(full_name: str, installation_id: int) -> str | None:
    # Imported here: warden.upgrade imports the accounts store, so a top-level import would cycle.
    from warden.upgrade.workflow import github_app

    return github_app().repo(full_name, installation_id).file_text(POLICY_PATH, None)


@router.get("/repos/{repo_id}/policy")
def repo_policy(repo_id: int, account: CurrentAccount) -> dict[str, Any]:
    """The policy a job on this repo would enforce: the committed file wins, else the preset."""
    repo = store.account_repo(account.id, repo_id)
    if repo is None:
        raise HTTPException(404, "repo not found")
    try:
        text = _committed_policy(repo.full_name, repo.installation_id)
    except GitHubError as e:
        raise HTTPException(503, "GitHub is unreachable; try again shortly") from e
    if text is not None:
        return {"source": "file", "path": POLICY_PATH, "text": text, **_structured(text)}
    preset = PRESETS[repo.preset]
    return {"source": "preset", "preset": repo.preset, "text": preset, **_structured(preset)}


def _structured(text: str) -> dict[str, Any]:
    """The rules as the gate reads them, for the dashboard's policy card. A file that does not
    parse gets the loader's error: jobs on it would fail the same way."""
    try:
        policy = load_policy(text).policy
    except PolicyError as e:
        return {"rules": [], "budget": {}, "error": str(e)}
    rules = [
        {
            "decision": decision,
            "id": rule.id,
            "tools": rule.tools,
            "branches": rule.branches,
            "paths": rule.paths,
            "bump": rule.bump,
            "files_changed_over": rule.files_changed_over,
            "reason": rule.reason,
        }
        for decision, group in (("deny", policy.deny), ("ask", policy.ask), ("allow", policy.allow))
        for rule in group
    ]
    return {"rules": rules, "budget": policy.budget.model_dump(exclude_none=True), "error": None}


@router.get("/quota")
def quota(account: CurrentAccount) -> dict[str, Any]:
    """Jobs today against the caps, the next reset, and whether new jobs are paused (D-32)."""
    return capacity.quota_for(account.id)
