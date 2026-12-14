"""The job page names the policy a job enforced instead of showing its hash (job detail API)."""

from warden.accounts.jobs import policy_source
from warden.accounts.presets import PRESETS
from warden.policy.loader import policy_hash


def test_a_preset_hash_reads_as_the_preset() -> None:
    assert policy_source(policy_hash(PRESETS["standard"])) == "standard"
    assert policy_source(policy_hash(PRESETS["strict"])) == "strict"


def test_any_other_hash_is_a_committed_file_and_none_means_no_policy() -> None:
    assert policy_source(policy_hash("version: 1\nallow: []\n")) == "file"
    assert policy_source(policy_hash(None)) == "none"
    assert policy_source(None) is None
