"""FlowMesh API application."""

from __future__ import annotations

import logging
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse

from backend import __version__
from backend.api import routes_executions, routes_system, routes_workflows
from backend.api.auth import APIKeyMiddleware, verify_startup_configuration
from backend.config import settings
from backend.db import assert_event_loop_supports_driver, dispose_db, init_db
from backend.engine.errors import FlowMeshError, SecurityError, WorkflowValidationError

logging.basicConfig(
    level=logging.DEBUG if settings.debug else logging.INFO,
    format="%(asctime)s %(levelname)-8s %(name)s %(message)s",
)
logger = logging.getLogger("flowmesh")


@asynccontextmanager
async def lifespan(app: FastAPI):
    # Fail fast on an unauthenticated production deployment, before the
    # service ever accepts a request.
    verify_startup_configuration()
    # Surface an incompatible event loop as an actionable message rather
    # than a driver-level error 30 frames deep.
    assert_event_loop_supports_driver()
    # create_all is fine for dev and the demo container; production uses
    # Alembic migrations (see docs/DEPLOYMENT.md).
    await init_db()
    logger.info(
        "FlowMesh %s started (env=%s, llm_provider=%s)",
        __version__,
        settings.environment,
        settings.llm_provider,
    )
    try:
        yield
    finally:
        await dispose_db()


app = FastAPI(
    title="FlowMesh API",
    description=(
        "Visual AI workflow and agent orchestration platform. Workflows are "
        "JSON graphs of typed nodes executed by a dependency-ordered engine "
        "with retries, timeouts and cancellation."
    ),
    version=__version__,
    lifespan=lifespan,
    docs_url="/docs",
    openapi_url="/openapi.json",
)

app.add_middleware(APIKeyMiddleware)

app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.cors_origin_list,
    allow_credentials=False,
    allow_methods=["GET", "POST", "PUT", "DELETE", "OPTIONS"],
    allow_headers=["Content-Type", "Authorization", "X-API-Key"],
)


@app.exception_handler(SecurityError)
async def security_error_handler(request: Request, exc: SecurityError) -> JSONResponse:
    logger.warning("security policy blocked a request: %s", exc.message)
    return JSONResponse(
        status_code=403,
        content={"error": "security_policy", "message": exc.message},
    )


@app.exception_handler(WorkflowValidationError)
async def validation_error_handler(
    request: Request, exc: WorkflowValidationError
) -> JSONResponse:
    return JSONResponse(
        status_code=422,
        content={"error": "validation_error", "message": exc.message, **exc.details},
    )


@app.exception_handler(FlowMeshError)
async def engine_error_handler(request: Request, exc: FlowMeshError) -> JSONResponse:
    return JSONResponse(
        status_code=400,
        content={
            "error": str(exc.category),
            "message": exc.message,
            "details": exc.details,
        },
    )


app.include_router(routes_system.router, prefix=settings.api_prefix)
app.include_router(routes_workflows.router, prefix=settings.api_prefix)
app.include_router(routes_executions.router, prefix=settings.api_prefix)


@app.get("/", tags=["system"])
async def root() -> dict[str, str]:
    return {
        "name": "FlowMesh",
        "version": __version__,
        "docs": "/docs",
        "api": settings.api_prefix,
    }
