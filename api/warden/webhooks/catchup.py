"""Catch-up for webhooks missed while Warden was down (D-24).

GitHub never retries a failed delivery. Every few minutes (production only) this asks GitHub for the
app's recent deliveries and redelivers each event that never got a 2xx: typically the 502s Caddy
returns while the API container restarts during a deploy. Redelivering is safe because handling is
idempotent: upgrade job IDs are deterministic and CI results deduplicate by check suite ID.

Not redelivered: events Warden answered with a 4xx (a deliberate rejection such as a bad signature),
events already tried `webhook_catchup_max_attempts` times, and events older than the lookback.
"""

import logging
from collections import defaultdict
from datetime import UTC, datetime, timedelta
from typing import Any

from dbos import DBOS

from warden.config import Settings, get_settings
from warden.integrations.github_app import GitHubApp
from warden.upgrade.workflow import github_app

log = logging.getLogger(__name__)

SCHEDULE_NAME = "github-webhook-catchup"


def _when(d: dict[str, Any]) -> datetime:
    return datetime.fromisoformat(str(d["delivered_at"]).replace("Z", "+00:00"))


def _code(d: dict[str, Any]) -> int:
    try:
        return int(d.get("status_code") or 0)  # 0: no HTTP response at all
    except (TypeError, ValueError):
        return 0


def to_redeliver(
    deliveries: list[dict[str, Any]], *, cutoff: datetime, max_attempts: int
) -> list[int]:
    """Delivery IDs to redeliver: the latest attempt of each event (guid) that never succeeded."""
    attempts: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for d in deliveries:
        if _when(d) >= cutoff:
            attempts[str(d["guid"])].append(d)
    out: list[int] = []
    for tries in attempts.values():
        codes = [_code(d) for d in tries]
        if any(200 <= c < 300 for c in codes) or any(400 <= c < 500 for c in codes):
            continue
        if len(tries) >= max_attempts:
            continue
        out.append(int(max(tries, key=_when)["id"]))
    return sorted(out)


def run_catchup(app: GitHubApp, settings: Settings, now: datetime) -> dict[str, Any]:
    cutoff = now - timedelta(seconds=settings.webhook_catchup_lookback_s)
    deliveries = app.deliveries()
    ids = to_redeliver(
        deliveries, cutoff=cutoff, max_attempts=settings.webhook_catchup_max_attempts
    )
    done: list[int] = []
    for delivery_id in ids:
        try:
            app.redeliver(delivery_id)
            done.append(delivery_id)
        except Exception:
            log.exception("redelivery failed", extra={"delivery_id": delivery_id})
    result = {"checked": len(deliveries), "redelivered": done}
    if done:
        log.warning("redelivered missed webhooks", extra=result)
    return result


def catchup_enabled(settings: Settings) -> bool:
    """Production only: elsewhere nothing receives GitHub's webhooks, and redelivering would send
    them to production anyway."""
    has_key = bool(settings.github_app_private_key_b64 or settings.github_app_private_key_path)
    return settings.warden_env == "prod" and bool(settings.github_app_id) and has_key


@DBOS.step()
def catchup_step() -> dict[str, Any]:
    settings = get_settings()
    if not catchup_enabled(settings):
        return {"skipped": "catch-up runs in production only"}
    try:
        return run_catchup(github_app(), settings, datetime.now(UTC))
    except Exception as e:  # GitHub down or key wrong: the next run tries again
        log.exception("webhook catch-up failed")
        return {"error": f"{type(e).__name__}: {e}"[:300]}


@DBOS.workflow()
def webhook_catchup(scheduled_at: datetime, context: Any) -> None:  # noqa: ANN401  (DBOS schedule signature)
    catchup_step()


def apply_catchup_schedule(settings: Settings) -> None:
    """Called after DBOS launch. Schedules live in the database, so disabling must delete it."""
    if catchup_enabled(settings):
        DBOS.apply_schedules(
            [
                {
                    "schedule_name": SCHEDULE_NAME,
                    "workflow_fn": webhook_catchup,
                    "schedule": settings.webhook_catchup_cron,
                }
            ]
        )
    elif DBOS.get_schedule(SCHEDULE_NAME) is not None:
        DBOS.delete_schedule(SCHEDULE_NAME)
