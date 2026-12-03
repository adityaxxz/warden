"""Catch-up of missed webhooks (D-24): what gets redelivered, paging, and the production gate."""

from datetime import UTC, datetime, timedelta
from typing import Any

from tests.fake_github import FakeGitHub, make_private_key
from tests.github_payloads import REPO
from warden.config import Settings
from warden.webhooks.catchup import catchup_enabled, run_catchup, to_redeliver

NOW = datetime(2026, 12, 3, 12, 0, tzinfo=UTC)
CUTOFF = NOW - timedelta(hours=71)


def d(id_: int, guid: str, code: int, minutes_ago: int = 5) -> dict[str, Any]:
    """A delivery as GET /app/hook/deliveries lists it (only the fields catch-up reads)."""
    at = (NOW - timedelta(minutes=minutes_ago)).isoformat().replace("+00:00", "Z")
    return {
        "id": id_,
        "guid": guid,
        "status_code": code,
        "delivered_at": at,
        "event": "check_suite",
    }


def _settings(**values: object) -> Settings:
    return Settings.model_validate({"database_url": "postgresql://x/y"} | values)


def test_only_events_that_never_succeeded_are_redelivered() -> None:
    deliveries = [
        d(1, "deploy-502", 502),
        d(2, "timeout", 0),  # no HTTP response at all
        d(3, "ok", 202),
        d(4, "recovered", 502, minutes_ago=10),
        d(5, "recovered", 202, minutes_ago=4),  # a later attempt succeeded
        d(6, "bad-signature", 401),  # deliberate rejection: retrying cannot help
        d(7, "old", 502, minutes_ago=72 * 60),  # past GitHub's redelivery window
    ]
    assert to_redeliver(deliveries, cutoff=CUTOFF, max_attempts=4) == [1, 2]


def test_the_latest_attempt_is_redelivered_and_attempts_are_capped() -> None:
    twice = [d(10, "g", 502, minutes_ago=20), d(11, "g", 503, minutes_ago=15)]
    assert to_redeliver(twice, cutoff=CUTOFF, max_attempts=4) == [11]
    four = [d(20 + i, "g", 502, minutes_ago=20 - i) for i in range(4)]
    assert to_redeliver(four, cutoff=CUTOFF, max_attempts=4) == []


def test_run_catchup_pages_through_deliveries_and_redelivers() -> None:
    fake = FakeGitHub(REPO)
    fake.deliveries = [d(100 + i, f"g{i}", 202) for i in range(250)] + [d(999, "lost", 502)]
    result = run_catchup(fake.app(make_private_key()), _settings(), NOW)
    assert result == {"checked": 251, "redelivered": [999]}  # found on the third page
    assert fake.redelivered == [999]


def test_catchup_runs_only_in_production_with_the_app_configured() -> None:
    key = {"github_app_id": "6020265", "github_app_private_key_b64": "eA=="}
    assert catchup_enabled(_settings(warden_env="prod", **key))
    assert not catchup_enabled(_settings(warden_env="dev", **key))
    assert not catchup_enabled(_settings(warden_env="prod"))
