"""Migrations.

A migration that has quietly diverged from the models is worse than no
migration: production gets a schema nobody tested against. These tests apply
the real migration scripts to a throwaway database and assert the result
matches ``Base.metadata`` exactly.
"""

from __future__ import annotations

import subprocess
import sys
import uuid
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent


def run_alembic(*args: str, database_url: str) -> subprocess.CompletedProcess:
    """Invoke the real alembic CLI, as a deploy would."""
    import os

    env = dict(os.environ)
    env["DATABASE_URL"] = database_url
    return subprocess.run(
        [sys.executable, "-m", "alembic", *args],
        cwd=ROOT,
        env=env,
        capture_output=True,
        text=True,
        timeout=180,
    )


@pytest.fixture
def scratch_db(tmp_path):
    path = tmp_path / f"migrations-{uuid.uuid4().hex}.db"
    return f"sqlite+aiosqlite:///{path.as_posix()}", path


class TestMigrations:
    def test_upgrade_creates_the_schema(self, scratch_db):
        url, path = scratch_db
        result = run_alembic("upgrade", "head", database_url=url)
        assert result.returncode == 0, result.stderr

        import sqlite3

        connection = sqlite3.connect(path)
        try:
            tables = {
                row[0]
                for row in connection.execute(
                    "SELECT name FROM sqlite_master WHERE type='table'"
                )
            }
        finally:
            connection.close()

        assert {"workflows", "executions", "node_executions"} <= tables
        assert "alembic_version" in tables

    def test_migration_matches_the_models(self, scratch_db):
        """`alembic check` fails if the models have drifted from the scripts.

        This is the test that keeps the two in step: change a model without
        adding a revision and this goes red.
        """
        url, _ = scratch_db
        assert run_alembic("upgrade", "head", database_url=url).returncode == 0

        result = run_alembic("check", database_url=url)
        assert result.returncode == 0, (
            "models have drifted from the migrations - generate a revision "
            f"with 'alembic revision --autogenerate'.\n{result.stdout}\n{result.stderr}"
        )
        assert "No new upgrade operations detected" in (
            result.stdout + result.stderr
        )

    def test_downgrade_is_reversible(self, scratch_db):
        """A migration you cannot roll back is not a migration."""
        url, path = scratch_db
        assert run_alembic("upgrade", "head", database_url=url).returncode == 0

        result = run_alembic("downgrade", "base", database_url=url)
        assert result.returncode == 0, result.stderr

        import sqlite3

        connection = sqlite3.connect(path)
        try:
            tables = {
                row[0]
                for row in connection.execute(
                    "SELECT name FROM sqlite_master WHERE type='table'"
                )
            }
        finally:
            connection.close()
        assert "workflows" not in tables
        assert "executions" not in tables

    def test_offline_sql_can_be_reviewed(self, scratch_db):
        """`--sql` must render without a database, so changes can be reviewed."""
        url, _ = scratch_db
        result = run_alembic("upgrade", "head", "--sql", database_url=url)
        assert result.returncode == 0, result.stderr
        assert "CREATE TABLE" in result.stdout.upper()


class TestSchemaPolicy:
    def test_development_creates_the_schema_automatically(self):
        from backend.config import Settings

        assert Settings(environment="development").should_create_schema is True

    def test_production_defers_to_migrations(self):
        from backend.config import Settings

        assert Settings(environment="production").should_create_schema is False

    def test_operator_can_override_either_way(self):
        from backend.config import Settings

        assert (
            Settings(
                environment="production", auto_create_schema=True
            ).should_create_schema
            is True
        )
        assert (
            Settings(
                environment="development", auto_create_schema=False
            ).should_create_schema
            is False
        )
