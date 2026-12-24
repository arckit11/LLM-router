"""Access control for the HTTP API.

With ``LLMOBS_API_KEY`` set, requests must send it as ``X-API-Key`` or
``Authorization: Bearer``.  Without it the API is open, which is only safe while
it listens on localhost (the docker-compose default).

Ingestion through Redis does not pass here; protect that with ``REDIS_PASSWORD``.
"""

import hmac
import os
from typing import Optional

from fastapi import Header, HTTPException, Request

_DEFAULT_ORIGINS = "http://localhost:3000,http://127.0.0.1:3000"


def api_key() -> str:
    return os.getenv("LLMOBS_API_KEY", "").strip()


def allowed_origins() -> list[str]:
    """Web origins that may call the API from a browser."""
    value = os.getenv("LLMOBS_CORS_ORIGINS") or _DEFAULT_ORIGINS
    return [origin.strip().rstrip("/") for origin in value.split(",") if origin.strip()]


async def require_api_key(
    request: Request,
    x_api_key: Optional[str] = Header(None),
    authorization: Optional[str] = Header(None),
) -> None:
    # CORS only stops a foreign page reading replies; it still sends simple
    # POSTs, so refuse state changes from origins we don't know.
    origin = request.headers.get("origin")
    if request.method not in ("GET", "HEAD") and origin:
        if origin not in allowed_origins() and "*" not in allowed_origins():
            raise HTTPException(status_code=403, detail="Origin not allowed")

    expected = api_key()
    if not expected:
        return
    supplied = x_api_key
    if not supplied and authorization and authorization.lower().startswith("bearer "):
        supplied = authorization[7:]
    if not supplied or not hmac.compare_digest(
        supplied.strip().encode(), expected.encode()
    ):
        raise HTTPException(
            status_code=401,
            detail="Invalid or missing API key",
            headers={"WWW-Authenticate": "Bearer"},
        )
