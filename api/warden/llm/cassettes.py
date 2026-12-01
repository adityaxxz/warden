"""Cassettes: every real LLM response is recorded so regrading and reports never spend quota twice.

Recorded at the HTTP level: the exact request body sent (no API keys) and the exact response body
received. Replay feeds the stored body back through the same parser, so a replay is faithful.
Files: <cassette_dir>/<provider>/<request_hash>.json
"""

import hashlib
import json
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel

CassetteMode = Literal["off", "record", "replay"]


def request_hash(provider: str, model: str, body: dict[str, Any]) -> str:
    canonical = json.dumps(
        {"provider": provider, "model": model, "body": body},
        sort_keys=True,
        separators=(",", ":"),
        default=str,
    )
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


class Cassette(BaseModel):
    request_hash: str
    provider: str
    model: str
    request_body: dict[str, Any]
    status: int
    response_body: dict[str, Any]
    response_headers: dict[str, str]
    recorded_at: datetime


class CassetteStore:
    def __init__(self, root: Path) -> None:
        self.root = root

    def _path(self, provider: str, key: str) -> Path:
        return self.root / provider / f"{key}.json"

    def load(self, provider: str, key: str) -> Cassette | None:
        path = self._path(provider, key)
        if not path.exists():
            return None
        return Cassette.model_validate_json(path.read_text(encoding="utf-8"))

    def save(
        self,
        *,
        provider: str,
        model: str,
        key: str,
        request_body: dict[str, Any],
        status: int,
        response_body: dict[str, Any],
        response_headers: dict[str, str],
    ) -> Path:
        cassette = Cassette(
            request_hash=key,
            provider=provider,
            model=model,
            request_body=request_body,
            status=status,
            response_body=response_body,
            response_headers=response_headers,
            recorded_at=datetime.now(UTC),
        )
        path = self._path(provider, key)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(cassette.model_dump_json(indent=2), encoding="utf-8")
        return path
