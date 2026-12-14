"""API key protection for the public API (D-20).

Every route except /health requires `Authorization: Bearer <WARDEN_API_KEY>`. In prod the app
refuses to start without a strong key, so it can never come up unprotected. Outside prod an unset
key leaves the API open for local development and tests (with a warning at startup).
GitHub webhooks (Phase 3) will authenticate with GitHub's HMAC signature instead.
"""

import secrets
from typing import Annotated, Any

from fastapi import Depends, HTTPException
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer

from warden.config import Settings, get_settings

MIN_KEY_LENGTH = 32

bearer_scheme = HTTPBearer(auto_error=False, description="WARDEN_API_KEY")


class InsecureConfig(RuntimeError):
    """The settings would expose the API without protection in production."""


def check_api_key_config(settings: Settings) -> None:
    """Fail fast at startup if prod has no key, or a key too short to resist guessing."""
    if settings.warden_env != "prod":
        return
    key = settings.warden_api_key or ""
    if len(key) < MIN_KEY_LENGTH:
        raise InsecureConfig(
            f"WARDEN_API_KEY must be set to at least {MIN_KEY_LENGTH} characters in prod"
        )
    read_key = settings.warden_eval_read_key
    if read_key and len(read_key) < MIN_KEY_LENGTH:
        raise InsecureConfig(
            f"WARDEN_EVAL_READ_KEY must be at least {MIN_KEY_LENGTH} characters in prod (or unset)"
        )
    if read_key and read_key == key:
        raise InsecureConfig("WARDEN_EVAL_READ_KEY must differ from WARDEN_API_KEY")


def api_docs_config(settings: Settings) -> dict[str, Any]:
    """FastAPI docs arguments: docs off in prod, so the API does not describe itself."""
    if settings.warden_env == "prod":
        return {"docs_url": None, "redoc_url": None, "openapi_url": None}
    return {}


def require_api_key(
    creds: Annotated[HTTPAuthorizationCredentials | None, Depends(bearer_scheme)],
) -> None:
    settings = get_settings()
    key = settings.warden_api_key
    if not key:
        if settings.warden_env == "prod":  # unreachable after the startup check; belt and braces
            raise HTTPException(status_code=503, detail="API key not configured")
        return
    supplied = creds.credentials if creds is not None else ""
    if not secrets.compare_digest(supplied.encode(), key.encode()):
        raise HTTPException(
            status_code=401,
            detail="missing or invalid API key",
            headers={"WWW-Authenticate": "Bearer"},
        )


# Attach to protected routes: `@app.get(..., dependencies=REQUIRE_KEY)`.
REQUIRE_KEY = [Depends(require_api_key)]
