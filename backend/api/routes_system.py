"""System introspection: health, node catalogue, provider and security config.

The editor builds its node palette and config forms from
``GET /system/node-types``, so the backend stays the single source of truth
for what a node type accepts.
"""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter
from sqlalchemy import text

from backend import __version__
from backend.config import settings
from backend.db import get_engine
from backend.nodes import list_specs
from backend.providers import SUPPORTED_PROVIDERS, get_provider
from backend.schemas.workflow import NodeTypeSpec
from backend.services.secrets import list_secret_names

router = APIRouter(tags=["system"])


@router.get("/health")
async def health() -> dict[str, Any]:
    """Liveness plus a real database round-trip (used by the compose healthcheck)."""
    database_ok = True
    database_error: str | None = None
    try:
        engine = get_engine()
        async with engine.connect() as connection:
            await connection.execute(text("SELECT 1"))
    except Exception as exc:
        database_ok = False
        database_error = f"{type(exc).__name__}: {exc}"[:200]

    return {
        "status": "ok" if database_ok else "degraded",
        "version": __version__,
        "environment": settings.environment,
        "database": {
            "ok": database_ok,
            "dialect": settings.database_url.split(":", 1)[0],
            "error": database_error,
        },
    }


@router.get("/system/node-types", response_model=list[NodeTypeSpec])
async def node_types() -> list[NodeTypeSpec]:
    return list_specs()


@router.get("/system/providers")
async def providers() -> dict[str, Any]:
    """Provider configuration and reachability. Never returns key material."""
    results = []
    for name in SUPPORTED_PROVIDERS:
        try:
            provider = get_provider(name)
            info = provider.describe()
            info.update(await provider.health())
        except Exception as exc:
            info = {"provider": name, "status": "error", "detail": str(exc)[:200]}
        results.append(info)
    return {"default": settings.llm_provider, "providers": results}


@router.get("/system/config")
async def public_config() -> dict[str, Any]:
    """Non-sensitive runtime limits, so the UI can show the real numbers."""
    return {
        "app_name": settings.app_name,
        "environment": settings.environment,
        "version": __version__,
        "limits": {
            "max_nodes_per_workflow": settings.max_nodes_per_workflow,
            "max_retry_attempts": settings.max_retry_attempts,
            "max_parallelism": settings.max_parallelism,
            "default_node_timeout_seconds": settings.default_node_timeout_seconds,
            "max_node_timeout_seconds": settings.max_node_timeout_seconds,
            "max_workflow_timeout_seconds": settings.max_workflow_timeout_seconds,
            "max_output_bytes": settings.max_output_bytes,
            "http_max_response_bytes": settings.http_max_response_bytes,
        },
        "security": {
            # Counts and names only -- no key or secret value ever leaves
            # the process.
            "auth": {
                "enabled": settings.auth_enabled,
                "keys_configured": len(settings.api_key_set),
                "unauthenticated_allowed": settings.allow_unauthenticated,
            },
            "http_allowlist": sorted(settings.http_allowlist_set),
            "allow_private_network": settings.allow_private_network,
            "secrets": list_secret_names(),
        },
        "llm": {
            "default_provider": settings.llm_provider,
            "supported_providers": list(SUPPORTED_PROVIDERS),
        },
    }
