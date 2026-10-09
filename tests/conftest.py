"""Shared test fixtures.

The environment is configured *before* any backend module is imported so the
settings singleton picks up a throwaway database and the mock LLM provider.
No test touches a vendor API or the developer's real ``.env``.

By default the suite runs against a throwaway SQLite file, so `pytest` works
with nothing installed. Set ``FLOWMESH_TEST_DATABASE_URL`` to run the exact
same suite against PostgreSQL -- the models use ``JSONB`` there and plain
``JSON`` on SQLite, so the Postgres run is what proves the variant actually
works:

    FLOWMESH_TEST_DATABASE_URL=postgresql+psycopg://postgres@127.0.0.1:5432/flowmesh pytest -q
"""

from __future__ import annotations

import contextlib
import os
import tempfile
import uuid
from collections.abc import AsyncGenerator
from pathlib import Path
from typing import Any

import pytest

_TEST_DB_DIR = Path(tempfile.gettempdir()) / "flowmesh-tests"
_TEST_DB_DIR.mkdir(parents=True, exist_ok=True)
_TEST_DB_PATH = _TEST_DB_DIR / f"test-{uuid.uuid4().hex}.db"

_OVERRIDE_DB_URL = os.environ.get("FLOWMESH_TEST_DATABASE_URL", "").strip()
USING_SQLITE = not _OVERRIDE_DB_URL.startswith("postgresql")

os.environ["DATABASE_URL"] = (
    _OVERRIDE_DB_URL or f"sqlite+aiosqlite:///{_TEST_DB_PATH.as_posix()}"
)
os.environ["LLM_PROVIDER"] = "mock"
os.environ["LLM_MODEL"] = "mock-small"
os.environ["ENVIRONMENT"] = "test"
os.environ["SECRET_ALLOWLIST"] = "DEMO_API_TOKEN,OPENAI_API_KEY"
os.environ["HTTP_ALLOWLIST"] = "httpbin.org,api.github.com,jsonplaceholder.typicode.com,localhost,127.0.0.1"
os.environ.setdefault("DEMO_API_TOKEN", "test-token-value-not-real")

import httpx  # noqa: E402
from sqlalchemy import text  # noqa: E402

from backend.db import dispose_db, get_engine, get_session, init_db  # noqa: E402
from backend.main import app  # noqa: E402
from backend.providers.mock import MockProvider  # noqa: E402
from backend.schemas.workflow import WorkflowGraph  # noqa: E402


@pytest.fixture(autouse=True)
def reset_mock_provider() -> None:
    """Scripted mock failures are counted per key; reset between tests."""
    MockProvider.reset_counters()


@pytest.fixture(scope="session", autouse=True)
async def _database():
    """One engine for the whole session.

    The engine pools connections that are bound to the running event loop, so
    creating and disposing it per test (across per-test loops) produces
    spurious "attached to a different loop" errors. One engine, one loop, and
    each test starts from empty tables instead.
    """
    await init_db()
    yield
    await dispose_db()
    if USING_SQLITE:
        # Windows can still hold the file handle briefly after dispose.
        with contextlib.suppress(OSError):
            _TEST_DB_PATH.unlink(missing_ok=True)


@pytest.fixture
async def db_session(_database) -> AsyncGenerator[Any, None]:
    """A clean database for each test that needs one."""
    await _drain_background_tasks()

    engine = get_engine()
    async with engine.begin() as connection:
        for table in ("node_executions", "executions", "workflows"):
            await connection.execute(text(f"DELETE FROM {table}"))

    from backend.db import get_session_factory

    factory = get_session_factory()
    async with factory() as session:
        yield session


async def _drain_background_tasks(timeout: float = 5.0) -> None:
    """Let fire-and-forget executions finish before the tables are cleared."""
    import asyncio

    from backend.api.routes_workflows import _BACKGROUND_TASKS

    pending = [task for task in _BACKGROUND_TASKS if not task.done()]
    if pending:
        await asyncio.wait(pending, timeout=timeout)


@pytest.fixture
async def client(db_session) -> AsyncGenerator[httpx.AsyncClient, None]:
    """HTTP client bound to the app, sharing the test's database session."""

    async def override_get_session():
        yield db_session

    app.dependency_overrides[get_session] = override_get_session
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(
        transport=transport, base_url="http://testserver"
    ) as http_client:
        yield http_client
    await _drain_background_tasks()
    app.dependency_overrides.clear()


# --------------------------------------------------------------------------
# Graph builders
# --------------------------------------------------------------------------
def make_graph(nodes: list[dict], edges: list[dict], settings: dict | None = None):
    return WorkflowGraph.model_validate(
        {"nodes": nodes, "edges": edges, "settings": settings or {}}
    )


def linear_graph(**overrides: Any) -> WorkflowGraph:
    """input -> llm -> output, the smallest useful workflow."""
    llm_config = {"prompt": "Say something about {{ input.topic }}"}
    llm_config.update(overrides.pop("llm_config", {}))
    llm_node: dict[str, Any] = {
        "id": "model",
        "type": "llm",
        "name": "Model",
        "config": llm_config,
    }
    llm_node.update(overrides)
    return make_graph(
        [
            {
                "id": "start",
                "type": "input",
                "name": "Start",
                "config": {"fields": [{"name": "topic", "type": "string"}]},
            },
            llm_node,
            {
                "id": "end",
                "type": "output",
                "name": "End",
                "config": {"value": "{{ nodes.model.text }}"},
            },
        ],
        [
            {"id": "e1", "source": "start", "target": "model"},
            {"id": "e2", "source": "model", "target": "end"},
        ],
    )


@pytest.fixture
def sample_workflow_payload() -> dict:
    return {
        "name": "Test Workflow",
        "description": "created by the test-suite",
        "graph": linear_graph().model_dump(mode="json"),
    }
