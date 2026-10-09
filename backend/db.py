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


def get_engine() -> AsyncEngine:
    global _engine
    if _engine is None:
        _engine = create_async_engine(settings.database_url, **_engine_kwargs())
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

    Fine for development and for the containerised demo.  A real deployment
    runs Alembic migrations instead; see docs/DEPLOYMENT.md.
    """
    engine = get_engine()
    async with engine.begin() as connection:
        if settings.is_sqlite:
            # Foreign keys are off by default in SQLite, which would silently
            # break ON DELETE CASCADE.
            from sqlalchemy import text

            await connection.execute(text("PRAGMA foreign_keys=ON"))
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
