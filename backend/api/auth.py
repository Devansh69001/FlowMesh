"""API key authentication.

FlowMesh executes user-authored documents that call out to the network, so an
unauthenticated instance is not merely "open data" -- it is an open
request-forwarder. Authentication is therefore on by the time anything is
deployed, and the server refuses to start in production without it.

Design notes:

* Keys are compared with :func:`hmac.compare_digest`, so a wrong key takes the
  same time to reject regardless of how much of it was right.
* Keys are never logged, never returned by any endpoint, and are redacted
  from error messages. ``GET /system/config`` reports only *how many* are
  configured.
* The check is middleware rather than a per-route dependency: a route added
  later is protected by default instead of silently public.
"""

from __future__ import annotations

import hmac
import logging
import secrets

from fastapi import Request
from fastapi.responses import JSONResponse
from starlette.middleware.base import BaseHTTPMiddleware

from backend.config import settings

logger = logging.getLogger("flowmesh.auth")

#: Accepted ways to present a key.
API_KEY_HEADER = "X-API-Key"
BEARER_PREFIX = "bearer "


class MissingAuthConfiguration(RuntimeError):
    """Raised at startup when production has no way to authenticate callers."""


def verify_startup_configuration() -> None:
    """Refuse to start an unauthenticated production deployment.

    An operator who genuinely terminates auth at a proxy can set
    ``ALLOW_UNAUTHENTICATED=true`` -- an explicit decision, recorded in the
    environment, rather than an accident of an unset variable.
    """
    if settings.auth_enabled:
        logger.info(
            "API key authentication is enabled (%d key(s) configured)",
            len(settings.api_key_set),
        )
        return

    if settings.is_production and not settings.allow_unauthenticated:
        raise MissingAuthConfiguration(
            "ENVIRONMENT is production but no API_KEYS are configured. Set "
            "API_KEYS to one or more secrets, or set ALLOW_UNAUTHENTICATED=true "
            "if authentication is genuinely handled by a proxy in front of "
            "this service. Generate a key with: "
            "python -c \"import secrets; print(secrets.token_urlsafe(32))\""
        )

    logger.warning(
        "API key authentication is DISABLED - every caller can read and run "
        "every workflow. Set API_KEYS before exposing this service."
    )


def extract_key(request: Request) -> str | None:
    """Read the key from ``X-API-Key`` or an ``Authorization: Bearer`` header."""
    header_key = request.headers.get(API_KEY_HEADER)
    if header_key:
        return header_key.strip()

    authorization = request.headers.get("Authorization", "")
    if authorization.lower().startswith(BEARER_PREFIX):
        return authorization[len(BEARER_PREFIX) :].strip()
    return None


def is_valid_key(candidate: str | None) -> bool:
    """Constant-time membership test against the configured keys."""
    if not candidate:
        return False
    # compare_digest against every key so the time taken does not reveal how
    # many keys exist or which one nearly matched.
    matched = False
    for key in settings.api_key_set:
        if hmac.compare_digest(candidate, key):
            matched = True
    return matched


def is_public_path(path: str) -> bool:
    normalised = path.rstrip("/") or "/"
    return any(
        normalised == public.rstrip("/") or path == public
        for public in settings.public_path_set
    )


class APIKeyMiddleware(BaseHTTPMiddleware):
    """Rejects unauthenticated requests when keys are configured."""

    async def dispatch(self, request: Request, call_next):
        if not settings.auth_enabled:
            return await call_next(request)

        # CORS preflight carries no custom headers by design.
        if request.method == "OPTIONS":
            return await call_next(request)

        if is_public_path(request.url.path):
            return await call_next(request)

        if is_valid_key(extract_key(request)):
            return await call_next(request)

        # Log the route, never the supplied key.
        logger.warning(
            "rejected unauthenticated request: %s %s",
            request.method,
            request.url.path,
        )
        return JSONResponse(
            status_code=401,
            content={
                "error": "unauthorized",
                "message": (
                    "A valid API key is required. Send it as an 'X-API-Key' "
                    "header or 'Authorization: Bearer <key>'."
                ),
            },
            headers={"WWW-Authenticate": "Bearer"},
        )


def generate_key() -> str:
    """Generate a key suitable for ``API_KEYS``."""
    return secrets.token_urlsafe(32)
