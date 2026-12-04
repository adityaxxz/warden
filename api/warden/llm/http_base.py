"""Shared HTTP plumbing for real providers: one POST, cassette record/replay, no retries.

Retries and waiting are the router's job, so a provider call either returns a response or raises.
"""

import logging
import re
from abc import ABC, abstractmethod
from typing import Any, Required, TypedDict

import httpx

from warden.llm.cassettes import CassetteMode, CassetteStore, request_hash
from warden.llm.types import (
    CassetteMiss,
    LLMRequest,
    LLMResponse,
    ProviderError,
    ProviderName,
)

log = logging.getLogger(__name__)


# Response headers worth keeping in cassettes (never request headers: those carry keys).
class HttpProviderOptions(TypedDict, total=False):
    api_key: Required[str | None]
    model: Required[str]
    timeout_s: float
    cassettes: CassetteStore | None
    cassette_mode: CassetteMode
    client: httpx.Client | None


_KEEP_HEADERS = re.compile(r"^(x-ratelimit-.*|retry-after|content-type)$", re.IGNORECASE)


class HttpLLMProvider(ABC):
    provider_name: ProviderName

    def __init__(
        self,
        *,
        api_key: str | None,
        model: str,
        timeout_s: float = 60.0,
        cassettes: CassetteStore | None = None,
        cassette_mode: CassetteMode = "off",
        client: httpx.Client | None = None,
    ) -> None:
        self._api_key = api_key
        self._model = model
        self._timeout_s = timeout_s
        self._cassettes = cassettes
        self._cassette_mode: CassetteMode = cassette_mode if cassettes else "off"
        self._client = client

    @property
    def name(self) -> ProviderName:
        return self.provider_name

    @property
    def model(self) -> str:
        return self._model

    # --- provider-specific pieces ---------------------------------------------------------
    @abstractmethod
    def estimate_tokens(self, request: LLMRequest) -> int: ...

    @abstractmethod
    def build_body(self, request: LLMRequest) -> dict[str, Any]: ...

    @abstractmethod
    def endpoint(self) -> str: ...

    @abstractmethod
    def auth_headers(self) -> dict[str, str]: ...

    @abstractmethod
    def parse(self, status: int, body: dict[str, Any], headers: dict[str, str]) -> LLMResponse:
        """Turn an HTTP response into an LLMResponse, or raise RateLimited / ProviderError."""

    # --- shared flow ------------------------------------------------------------------------
    def generate(self, request: LLMRequest) -> LLMResponse:
        body = self.build_body(request)
        key = request_hash(self.provider_name, self._model, body)

        if self._cassette_mode == "replay":
            if self._cassettes is None:
                raise CassetteMiss("replay mode without a cassette store")
            cassette = self._cassettes.load(self.provider_name, key)
            if cassette is None:
                raise CassetteMiss(f"no cassette for {self.provider_name} request {key[:12]}")
            resp = self.parse(cassette.status, cassette.response_body, cassette.response_headers)
            return resp.model_copy(update={"from_cassette": True})

        if not self._api_key:
            raise ProviderError(f"{self.provider_name}: API key not configured")
        status, resp_body, headers = self._post(body)
        response = self.parse(status, resp_body, headers)  # raises on errors: nothing recorded
        if self._cassette_mode == "record" and self._cassettes is not None:
            self._record(key, body, status, resp_body, headers)
        return response

    def _record(
        self,
        key: str,
        body: dict[str, Any],
        status: int,
        resp_body: dict[str, Any],
        headers: dict[str, str],
    ) -> None:
        """Never let a cassette write failure lose a paid-for (quota-spending) response."""
        if self._cassettes is None:
            return
        try:
            self._cassettes.save(
                provider=self.provider_name,
                model=self._model,
                key=key,
                request_body=body,
                status=status,
                response_body=resp_body,
                response_headers=headers,
            )
        except OSError as exc:
            log.warning(
                "cassette write failed", extra={"provider": self.provider_name, "error": repr(exc)}
            )

    def _post(self, body: dict[str, Any]) -> tuple[int, dict[str, Any], dict[str, str]]:
        headers = {"Content-Type": "application/json", **self.auth_headers()}
        try:
            if self._client is not None:
                r = self._client.post(self.endpoint(), json=body, headers=headers)
            else:
                with httpx.Client(timeout=self._timeout_s) as client:
                    r = client.post(self.endpoint(), json=body, headers=headers)
        except httpx.HTTPError as exc:
            raise ProviderError(
                f"{self.provider_name}: transport error: {exc!r}", transient=True
            ) from exc
        try:
            parsed: Any = r.json()
        except ValueError:
            parsed = {"raw": r.text[:2000]}
        if not isinstance(parsed, dict):
            parsed = {"raw": parsed}
        kept = {k.lower(): v for k, v in r.headers.items() if _KEEP_HEADERS.match(k)}
        return r.status_code, parsed, kept  # pyright: ignore[reportUnknownVariableType]


_DURATION = re.compile(r"(?:(\d+(?:\.\d+)?)h)?(?:(\d+(?:\.\d+)?)m(?!s))?(?:(\d+(?:\.\d+)?)s)?$")


def parse_duration_s(value: str | None) -> float | None:
    """Parse Groq-style durations like '2m59.56s', '7.66s', '1h2m', '450ms' into seconds."""
    if not value:
        return None
    v = value.strip()
    if v.endswith("ms"):
        try:
            return float(v[:-2]) / 1000
        except ValueError:
            return None
    try:
        return float(v)
    except ValueError:
        pass
    m = _DURATION.match(v)
    if not m or not any(m.groups()):
        return None
    h, mi, s = (float(g) if g else 0.0 for g in m.groups())
    return h * 3600 + mi * 60 + s
