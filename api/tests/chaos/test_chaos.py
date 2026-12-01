"""Short chaos run (CI): N jobs, one worker crash each, zero duplicate side effects.

uv run pytest -m chaos            # 5 jobs; CHAOS_JOBS=50 for the full run
"""

import os
from pathlib import Path

import pytest

from tests.chaos.harness import run

pytestmark = [pytest.mark.chaos, pytest.mark.integration]


def test_every_job_survives_a_crash_without_duplicate_side_effects(tmp_path: Path) -> None:
    jobs = int(os.environ.get("CHAOS_JOBS", "5"))
    outcomes = run(jobs, seed=int(os.environ.get("CHAOS_SEED", "2024")), workdir=tmp_path)

    failures = [o for o in outcomes if not o.ok]
    assert not failures, "\n".join(f"{o.job_id}: {o.plan} -> {o}" for o in failures)
    assert sum(o.duplicate_effects for o in outcomes) == 0
    # The gap crashes must actually exercise the idempotency key: the side-effect step re-ran.
    gap = [o for o in outcomes if o.kind == "gap" and o.crashed]
    assert gap, "no crash landed in the effect-to-checkpoint gap"
    assert all(o.replayed_attempts == 1 for o in gap), [o.replayed_attempts for o in gap]


def test_negative_control_harness_detects_duplicates_when_keys_are_ignored(tmp_path: Path) -> None:
    """If the backend ignored idempotency keys, a crash in the gap must show up as a duplicate.
    This proves the zero above is a real measurement, not a harness that cannot see failures."""
    outcomes = run(2, seed=2024, workdir=tmp_path, ignore_idempotency=True)
    gap = [o for o in outcomes if o.kind == "gap" and o.crashed]
    assert gap and all(o.duplicate_effects == 1 for o in gap), [vars(o) for o in outcomes]
    assert not all(o.ok for o in outcomes)
