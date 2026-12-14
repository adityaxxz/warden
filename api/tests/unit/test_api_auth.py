"""API key protection (D-20): routes, startup guard, docs switch. No DBOS, no database."""

import asyncio
from collections.abc import Iterator
from typing import Any

import httpx
import pytest

from warden.api_auth import InsecureConfig, api_docs_config, check_api_key_config
from warden.config import Settings, get_settings
from warden.db.sandbox import SandboxUsage
from warden.llm.budget import ProviderLimits
from warden.llm.fake import FakeLLM
from warden.llm.ledger import InMemoryLedger
from warden.llm.router import LLMRouter
from warden.llm.runtime import set_router
from warden.main import app

KEY = "k" * 40


class Client:
    """Calls the ASGI app in-process. ASGITransport skips the lifespan, so DBOS never starts."""

    def request(self, method: str, path: str, **kwargs: Any) -> httpx.Response:
        async def go() -> httpx.Response:
            transport = httpx.ASGITransport(app=app)
            async with httpx.AsyncClient(transport=transport, base_url="http://test") as c:
                return await c.request(method, path, **kwargs)

        return asyncio.run(go())

    def get(self, path: str, **kwargs: Any) -> httpx.Response:
        return self.request("GET", path, **kwargs)


@pytest.fixture
def client(monkeypatch: pytest.MonkeyPatch) -> Iterator[Client]:
    """The app with an API key configured."""
    monkeypatch.setenv("WARDEN_API_KEY", KEY)
    get_settings.cache_clear()
    limits = {"gemini": ProviderLimits(provider="gemini", rpm=15, rpd=500)}
    set_router(LLMRouter({"gemini": FakeLLM(name="gemini")}, InMemoryLedger(limits)))

    # /budget also reports sandbox credit from Postgres; this module runs without a database.
    def no_sandbox_usage(_settings: Settings) -> SandboxUsage:
        return SandboxUsage(0, 0.0, 0.0)

    monkeypatch.setattr("warden.main.sandbox_usage", no_sandbox_usage)
    yield Client()
    set_router(None)
    get_settings.cache_clear()


def _settings(**values: object) -> Settings:
    return Settings.model_validate({"database_url": "postgresql://x/y", **values})


def test_health_stays_public(client: Client) -> None:
    assert client.get("/health").status_code == 200


@pytest.mark.parametrize(
    ("method", "path"),
    [("GET", "/budget"), ("POST", "/jobs"), ("GET", "/jobs/some-id")],
)
@pytest.mark.parametrize(
    "headers",
    [
        {},
        {"Authorization": "Bearer wrong-key"},
        {"Authorization": f"Basic {KEY}"},
        {"Authorization": f"Bearer {KEY}x"},
    ],
    ids=["missing", "wrong", "wrong-scheme", "longer"],
)
def test_protected_routes_reject_bad_credentials(
    client: Client, method: str, path: str, headers: dict[str, str]
) -> None:
    r = client.request(method, path, headers=headers, json={"kind": "hello"})
    assert r.status_code == 401
    assert r.headers["www-authenticate"] == "Bearer"
    assert r.json() == {"detail": "missing or invalid API key"}


def test_correct_key_is_accepted(client: Client) -> None:
    r = client.get("/budget", headers={"Authorization": f"Bearer {KEY}"})
    assert r.status_code == 200
    assert "gemini" in r.json()["providers"]
    assert r.json()["sandbox"]["credit_remaining_usd"] == 100.0


def test_prod_refuses_to_start_without_a_strong_key() -> None:
    with pytest.raises(InsecureConfig):
        check_api_key_config(_settings(warden_env="prod"))
    with pytest.raises(InsecureConfig):
        check_api_key_config(_settings(warden_env="prod", warden_api_key="short"))
    check_api_key_config(_settings(warden_env="prod", warden_api_key=KEY))
    check_api_key_config(_settings(warden_env="dev"))  # open API allowed outside prod


def test_docs_are_off_in_prod_only() -> None:
    assert api_docs_config(_settings(warden_env="prod")) == {
        "docs_url": None,
        "redoc_url": None,
        "openapi_url": None,
    }
    assert api_docs_config(_settings(warden_env="dev")) == {}


def test_prod_refuses_a_weak_or_duplicate_eval_read_key() -> None:
    admin_key = "a" * 40
    check_api_key_config(_settings(warden_env="prod", warden_api_key=admin_key))  # unset is fine
    check_api_key_config(
        _settings(warden_env="prod", warden_api_key=admin_key, warden_eval_read_key="r" * 40)
    )
    with pytest.raises(InsecureConfig, match="EVAL_READ_KEY must be at least"):
        check_api_key_config(
            _settings(warden_env="prod", warden_api_key=admin_key, warden_eval_read_key="short")
        )
    with pytest.raises(InsecureConfig, match="must differ"):
        check_api_key_config(
            _settings(warden_env="prod", warden_api_key=admin_key, warden_eval_read_key=admin_key)
        )
