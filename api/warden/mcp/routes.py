"""Settings routes for MCP tokens (D-12): session cookie with the CSRF Origin check.

- `GET /me/tokens`: the account's active tokens (name, prefix, created, last used)
- `POST /me/tokens`: create one; the plain token is in this response only
- `DELETE /me/tokens/{id}`: revoke
"""

from typing import Any

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field

from warden.auth.guards import CurrentAccount
from warden.mcp import tokens

router = APIRouter(prefix="/me/tokens", tags=["mcp"])


class NewToken(BaseModel):
    name: str = Field(min_length=1, max_length=60)


@router.get("")
def list_tokens(account: CurrentAccount) -> dict[str, Any]:
    return {"tokens": [t.as_dict() for t in tokens.active(account.id)]}


@router.post("")
def create_token(body: NewToken, account: CurrentAccount) -> dict[str, Any]:
    try:
        plain, view = tokens.create(account.id, body.name)
    except tokens.TooManyTokens as e:
        raise HTTPException(409, str(e)) from None
    return {"token": plain, **view.as_dict()}


@router.delete("/{token_id}")
def revoke_token(token_id: int, account: CurrentAccount) -> dict[str, Any]:
    if not tokens.revoke(account.id, token_id):
        raise HTTPException(404, "no such token")
    return {"revoked": token_id}
