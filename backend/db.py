"""Async database engine and session management.

Postgres is the production target; SQLite (aiosqlite) is supported so the
project can be cloned and run -- and tested in CI -- with no services to
start.  The same models and the same SQL run against both.
"""

from __future__ import annotations

import asyncio
import logging
import sys
from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager

from sqlalchemy import event
from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)

from backend.config import settings
from backend.models import Base

logger = logging.getLogger("flowmesh.db")

_engine: AsyncEngine | None = None
_session_factory: async_sessionmaker[AsyncSession] | None = None


def _needs_selector_loop() -> bool:
    """True when the configured driver cannot use this platform's default loop.

    Python defaults to ``ProactorEventLoop`` on Windows and psycopg's async
    mode refuses to run on it, so every connection raises
    ``InterfaceError: Psycopg cannot use the 'ProactorEventLoop'``. Containers
    run Linux, so this never surfaces in Docker -- it only bites someone
    running the documented Postgres setup natively on Windows.
    """
    return sys.platform == "win32" and (
        "psycopg" in settings.database_url or "asyncpg" in settings.database_url
    )


def _ensure_compatible_event_loop_policy() -> None:
    """Set the selector policy for callers that honour it.

    ``asyncio.run()`` with no explicit ``loop_factory`` -- the test-suite, the
    seeding script, the CLI -- picks its loop from the global policy, so this
    is enough for them. It is deliberately *not* enough for uvicorn, which
    since 0.36 passes an explicit ``loop_factory`` that beats any policy; that
    path is handled by the ``python -m backend`` entrypoint instead.
    """
    if not _needs_selector_loop():
        return

    selector_policy = getattr(asyncio, "WindowsSelectorEventLoopPolicy", None)
    if selector_policy is None:  # pragma: no cover - non-Windows builds
        return
    if isinstance(asyncio.get_event_loop_policy(), selector_policy):
        return

    asyncio.set_event_loop_policy(selector_policy())
    logger.info(
        "selected the asyncio selector event loop policy for async Postgres on Windows"
    )


def assert_event_loop_supports_driver() -> None:
    """Fail at startup with an actionable message instead of a cryptic one.

    Without this, launching ``uvicorn backend.main:app`` on Windows against
    Postgres dies inside psycopg with an error that says nothing about how to
    fix it.
    """
    if not _needs_selector_loop():
        return
    proactor = getattr(asyncio, "ProactorEventLoop", None)
    if proactor is None:  # pragma: no cover - non-Windows builds
        return
    try:
        running = asyncio.get_running_loop()
    except RuntimeError:  # pragma: no cover - not inside a loop
        return
    if isinstance(running, proactor):
        raise RuntimeError(
            "This process is running on asyncio's ProactorEventLoop, which the "
            "async Postgres driver cannot use. Start the API with "
            "'python -m backend' (it selects a compatible loop), or add "
            "'--reload', or use the SQLite DATABASE_URL for local development. "
            "See docs/DEPLOYMENT.md."
        )


_ensure_compatible_event_loop_policy()


def _engine_kwargs() -> dict:
    kwargs: dict = {"echo": settings.db_echo, "future": True}
    if settings.is_sqlite:
        # SQLite has no server-side pool to size, and check_same_thread must
        # be off for the async driver.
        kwargs["connect_args"] = {"check_same_thread": False}
    else:
        kwargs.update(
            pool_size=10,
            max_overflow=20,
            pool_pre_ping=True,  # survive Postgres restarts / idle timeouts
            pool_recycle=1800,
        )
    return kwargs


def _enforce_sqlite_foreign_keys(engine: AsyncEngine) -> None:
    """Turn on foreign key enforcement for every SQLite connection.

    SQLite defaults ``foreign_keys`` to OFF and the setting is **per
    connection**, not per database. Issuing the pragma once at startup only
    configures whichever pooled connection happened to serve that call, so
    ``ON DELETE CASCADE`` fires or does not fire depending on which
    connection a request is handed -- deleting a workflow would leave its
    executions behind as orphans.

    Postgres enforces the constraint itself, so this is the one place the two
    backends genuinely differ and it has to be closed explicitly.
    """
    if not settings.is_sqlite:
        return

    @event.listens_for(engine.sync_engine, "connect")
    def _set_sqlite_pragma(dbapi_connection, _connection_record):
        cursor = dbapi_connection.cursor()
        cursor.execute("PRAGMA foreign_keys=ON")
        cursor.close()


def get_engine() -> AsyncEngine:
    global _engine
    if _engine is None:
        _engine = create_async_engine(settings.database_url, **_engine_kwargs())
        _enforce_sqlite_foreign_keys(_engine)
    return _engine


def get_session_factory() -> async_sessionmaker[AsyncSession]:
    global _session_factory
    if _session_factory is None:
        _session_factory = async_sessionmaker(
            bind=get_engine(), expire_on_commit=False, class_=AsyncSession
        )
    return _session_factory


async def init_db() -> None:
    """Create tables if they are missing.

    Skipped in production, where ``alembic upgrade head`` owns the schema so
    a change is a reviewed migration rather than a side effect of a deploy.
    ``AUTO_CREATE_SCHEMA`` overrides the default either way.
    """
    if not settings.should_create_schema:
        logger.info(
            "schema creation skipped (environment=%s); apply migrations with "
            "'alembic upgrade head'",
            settings.environment,
        )
        # Still build the engine so the connect listeners are registered.
        get_engine()
        return

    engine = get_engine()
    # Foreign keys are enforced by the connect listener registered in
    # get_engine(), which covers every pooled connection rather than just
    # this one.
    async with engine.begin() as connection:
        await connection.run_sync(Base.metadata.create_all)


async def dispose_db() -> None:
    global _engine, _session_factory
    if _engine is not None:
        await _engine.dispose()
    _engine = None
    _session_factory = None


async def get_session() -> AsyncGenerator[AsyncSession, None]:
    """FastAPI dependency: one session per request, rolled back on error."""
    factory = get_session_factory()
    async with factory() as session:
        try:
            yield session
        except Exception:
            await session.rollback()
            raise


@asynccontextmanager
async def session_scope() -> AsyncGenerator[AsyncSession, None]:
    """Standalone session for background tasks and scripts."""
    factory = get_session_factory()
    async with factory() as session:
        try:
            yield session
            await session.commit()
        except Exception:
            await session.rollback()
            raise
