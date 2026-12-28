"""Alembic environment.

Reads ``DATABASE_URL`` from the application settings rather than
``alembic.ini``, so migrations always target the same database the app does
and no credentials live in a tracked file.

The async driver URL is converted to its sync equivalent: Alembic runs
migrations synchronously, and there is no reason to drag an event loop into
a schema change.
"""

from __future__ import annotations

import re
from logging.config import fileConfig

from alembic import context
from sqlalchemy import engine_from_config, pool

from backend.config import settings
from backend.models import Base

config = context.config

if config.config_file_name is not None:
    fileConfig(config.config_file_name)

target_metadata = Base.metadata

#: async driver -> sync driver, so one DATABASE_URL serves both.
_ASYNC_TO_SYNC = {
    "postgresql+psycopg": "postgresql+psycopg",  # psycopg 3 is both
    "postgresql+asyncpg": "postgresql+psycopg",
    "sqlite+aiosqlite": "sqlite",
}


def sync_database_url() -> str:
    url = settings.database_url
    for async_driver, sync_driver in _ASYNC_TO_SYNC.items():
        if url.startswith(async_driver + ":"):
            return re.sub(f"^{re.escape(async_driver)}:", f"{sync_driver}:", url)
    return url


def run_migrations_offline() -> None:
    """Emit SQL to stdout without connecting -- useful for review."""
    context.configure(
        url=sync_database_url(),
        target_metadata=target_metadata,
        literal_binds=True,
        dialect_opts={"paramstyle": "named"},
        compare_type=True,
        # SQLite cannot ALTER most things in place; batch mode rewrites the
        # table instead, so the same migration runs on both backends.
        render_as_batch=settings.is_sqlite,
    )
    with context.begin_transaction():
        context.run_migrations()


def run_migrations_online() -> None:
    section = config.get_section(config.config_ini_section, {})
    section["sqlalchemy.url"] = sync_database_url()

    connectable = engine_from_config(
        section, prefix="sqlalchemy.", poolclass=pool.NullPool
    )

    with connectable.connect() as connection:
        context.configure(
            connection=connection,
            target_metadata=target_metadata,
            compare_type=True,
            render_as_batch=settings.is_sqlite,
        )
        with context.begin_transaction():
            context.run_migrations()


if context.is_offline_mode():
    run_migrations_offline()
else:
    run_migrations_online()
