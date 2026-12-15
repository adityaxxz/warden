"""The job page names the policy a job enforced instead of showing its hash (job detail API)."""

from types import SimpleNamespace
from typing import Any, cast

import pytest

from warden.accounts.jobs import policy_source
from warden.accounts.presets import PRESETS
from warden.policy.loader import policy_hash
from warden.tools import github as github_tools
from warden.tools.github import UpgradeBackend


def test_a_preset_hash_reads_as_the_preset() -> None:
    assert policy_source(policy_hash(PRESETS["standard"])) == "standard"
    assert policy_source(policy_hash(PRESETS["strict"])) == "strict"


def test_any_other_hash_is_a_committed_file_and_none_means_no_policy() -> None:
    assert policy_source(policy_hash("version: 1\nallow: []\n")) == "file"
    assert policy_source(policy_hash(None)) == "none"
    assert policy_source(None) is None


def test_the_source_saved_at_the_start_wins_over_the_hash() -> None:
    # A preset edited after the job ran: the old hash matches nothing, the saved name still holds.
    assert policy_source("0" * 64, "strict") == "strict"
    assert policy_source(policy_hash(PRESETS["standard"]), "file") == "file"


class _GitHub:
    def __init__(self, text: str | None) -> None:
        self.text = text

    def file_text(self, path: str, ref: str) -> str | None:
        return self.text


def _backend(committed: str | None) -> UpgradeBackend:
    backend = object.__new__(UpgradeBackend)
    backend.github = cast(Any, _GitHub(committed))
    backend.target = cast(Any, SimpleNamespace(repo="me/app", base_branch="main"))
    return backend


def _strict_repo(repo: str) -> Any:
    return SimpleNamespace(preset="strict")


def _no_repo(repo: str) -> None:
    return None


def test_the_upgrade_backend_reports_where_its_policy_came_from(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(github_tools.accounts, "enabled_repo", _strict_repo)
    committed = _backend("version: 1\n")
    assert committed.policy_text() == "version: 1\n" and committed.policy_origin == "file"
    preset = _backend(None)
    assert preset.policy_text() == PRESETS["strict"] and preset.policy_origin == "strict"
    monkeypatch.setattr(github_tools.accounts, "enabled_repo", _no_repo)
    none = _backend(None)
    assert none.policy_text() is None and none.policy_origin is None
