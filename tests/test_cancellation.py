"""Durable cancellation.

The in-process registry only reaches runs owned by the worker that receives
the cancel request. These tests cover the path that does not depend on it:
the request sets a flag in the database, and whichever worker is executing
the run observes it and tears the run down.

A second worker is simulated by emptying the registry, which is exactly what
the receiving process sees when another one owns the run.
"""

from __future__ import annotations

import asyncio
import time

import pytest

from backend.enums import ExecutionStatus
from backend.models import Execution
from backend.schemas.workflow import WorkflowCreate
from backend.services import execution_service, workflow_service
from tests.conftest import linear_graph, make_graph


def slow_workflow_graph(delay_seconds: float = 8.0):
    """A workflow whose middle node sleeps long enough to be cancelled."""
    return make_graph(
        [
            {"id": "start", "type": "input", "config": {}},
            {
                "id": "slow",
                "type": "llm",
                "timeout_seconds": 60,
                "retry": {"max_attempts": 1},
                "config": {
                    "prompt": "x",
                    "simulate": {"delay_seconds": delay_seconds},
                },
            },
            {"id": "end", "type": "output", "config": {"value": "done"}},
        ],
        [
            {"id": "e1", "source": "start", "target": "slow"},
            {"id": "e2", "source": "slow", "target": "end"},
        ],
    )


async def _create_run(db_session, graph, trigger: dict | None = None):
    workflow = await workflow_service.create_workflow(
        db_session, WorkflowCreate(name="Cancellable", graph=graph)
    )
    execution = await execution_service.create_execution(
        db_session, workflow, trigger if trigger is not None else {}
    )
    return workflow, execution


async def _reload(execution_id: str) -> Execution:
    """Read the row through a fresh session, as another worker would."""
    async with execution_service.session_scope() as session:
        row = await session.get(Execution, execution_id)
        # Touch the columns while the session is live so the detached object
        # the caller inspects needs no further IO.
        _ = (row.status, row.cancel_requested, row.finished_at)
        return row


class TestDurableFlag:
    async def test_new_executions_are_not_cancel_requested(self, db_session):
        _, execution = await _create_run(db_session, linear_graph(), {"topic": "x"})
        assert execution.cancel_requested is False

    async def test_cancel_sets_the_durable_flag(self, db_session):
        _, execution = await _create_run(db_session, slow_workflow_graph())

        await execution_service.cancel_execution(db_session, execution.id)

        row = await _reload(execution.id)
        assert row.cancel_requested is True

    async def test_queued_run_nobody_owns_is_finalised(self, db_session):
        """Nothing will ever poll the flag, so it must not be left dangling."""
        _, execution = await _create_run(db_session, slow_workflow_graph())
        assert await execution_service.registry.active_ids() == []

        await execution_service.cancel_execution(db_session, execution.id)

        row = await _reload(execution.id)
        assert row.status == str(ExecutionStatus.CANCELLED)
        assert row.finished_at is not None

    async def test_cancelling_a_finished_run_is_a_no_op(self, db_session):
        workflow, execution = await _create_run(
            db_session, linear_graph(), {"topic": "x"}
        )
        await execution_service.run_execution(execution.id, workflow.graph)

        before = await _reload(execution.id)
        assert before.status == str(ExecutionStatus.COMPLETED)

        await execution_service.cancel_execution(db_session, execution.id)

        after = await _reload(execution.id)
        assert after.status == str(ExecutionStatus.COMPLETED)
        assert after.cancel_requested is False


class TestCrossWorkerCancellation:
    async def test_run_stops_when_only_the_durable_flag_is_set(self, db_session):
        """The cross-worker path: no registry entry, flag alone must stop it.

        This is the case the previous implementation could not handle -- a
        cancel arriving at a worker that does not own the run.
        """
        workflow, execution = await _create_run(db_session, slow_workflow_graph(8.0))

        started = time.perf_counter()
        task = asyncio.create_task(
            execution_service.run_execution(execution.id, workflow.graph)
        )
        await asyncio.sleep(0.6)  # let the slow node start

        # Simulate the request landing on a different worker: clear the
        # in-process registry so only the database flag remains.
        await execution_service.registry.unregister(execution.id)
        assert await execution_service.registry.active_ids() == []

        async with execution_service.session_scope() as session:
            row = await session.get(Execution, execution.id)
            row.cancel_requested = True

        outcome = await asyncio.wait_for(task, timeout=20)
        elapsed = time.perf_counter() - started

        assert outcome.status is ExecutionStatus.CANCELLED
        # Must stop on the poll, not wait out the node's full 8s sleep.
        assert elapsed < 5.0, f"durable cancel was not observed ({elapsed:.2f}s)"

    async def test_cancelled_run_is_persisted_as_cancelled(self, db_session):
        workflow, execution = await _create_run(db_session, slow_workflow_graph(8.0))

        task = asyncio.create_task(
            execution_service.run_execution(execution.id, workflow.graph)
        )
        await asyncio.sleep(0.6)
        await execution_service.registry.unregister(execution.id)
        async with execution_service.session_scope() as session:
            row = await session.get(Execution, execution.id)
            row.cancel_requested = True

        await asyncio.wait_for(task, timeout=20)

        async with execution_service.session_scope() as session:
            stored = await execution_service.get_execution(session, execution.id)
            status = stored.status
            by_node = {n.node_id: n.status for n in stored.node_executions}
        assert status == str(ExecutionStatus.CANCELLED)
        assert by_node["slow"] == "CANCELLED"

    async def test_fast_path_still_beats_the_poll(self, db_session):
        """Same-worker cancels must not regress to polling latency."""
        workflow, execution = await _create_run(db_session, slow_workflow_graph(8.0))

        task = asyncio.create_task(
            execution_service.run_execution(execution.id, workflow.graph)
        )
        await asyncio.sleep(0.4)

        started = time.perf_counter()
        await execution_service.cancel_execution(db_session, execution.id)
        outcome = await asyncio.wait_for(task, timeout=20)
        elapsed = time.perf_counter() - started

        assert outcome.status is ExecutionStatus.CANCELLED
        assert elapsed < execution_service.CANCEL_POLL_SECONDS, (
            f"same-worker cancel took {elapsed:.2f}s, which looks like it "
            "waited for the durable poll instead of signalling directly"
        )

    async def test_watcher_does_not_disturb_a_normal_run(self, db_session):
        """The poller must be invisible to runs that are never cancelled."""
        workflow, execution = await _create_run(
            db_session, linear_graph(), {"topic": "x"}
        )
        outcome = await execution_service.run_execution(execution.id, workflow.graph)
        assert outcome.status is ExecutionStatus.COMPLETED

        # And it must not leave a stray task behind.
        lingering = [
            t
            for t in asyncio.all_tasks()
            if t.get_name().startswith("cancel-watch:") and not t.done()
        ]
        assert lingering == []


class TestAPICancellation:
    async def test_cancel_endpoint_sets_the_flag(self, client):
        created = await client.post(
            "/api/v1/workflows",
            json={
                "name": "Slow",
                "graph": slow_workflow_graph(8.0).model_dump(mode="json"),
            },
        )
        workflow_id = created.json()["id"]

        started = await client.post(
            f"/api/v1/workflows/{workflow_id}/execute",
            json={"input": {}, "wait": False},
        )
        execution_id = started.json()["id"]
        await asyncio.sleep(0.5)

        response = await client.post(f"/api/v1/executions/{execution_id}/cancel")
        assert response.status_code == 200

        for _ in range(60):
            await asyncio.sleep(0.2)
            polled = await client.get(f"/api/v1/executions/{execution_id}")
            if polled.json()["status"] == "CANCELLED":
                break
        assert polled.json()["status"] == "CANCELLED"

    async def test_cancelling_an_unknown_execution_is_404(self, client):
        response = await client.post("/api/v1/executions/nope/cancel")
        assert response.status_code == 404


@pytest.mark.parametrize("poll_seconds", [execution_service.CANCEL_POLL_SECONDS])
def test_poll_interval_is_sane(poll_seconds):
    """Slow enough not to hammer the database, fast enough to feel responsive."""
    assert 0.25 <= poll_seconds <= 5.0


class TestReferentialIntegrity:
    """SQLite enforces foreign keys per connection, not per database.

    Setting the pragma once at startup only configures whichever pooled
    connection served that call, so ON DELETE CASCADE fired or did not fire
    depending on which connection a request was handed -- deleting a
    workflow left its executions behind as orphans. These tests assert the
    guarantee directly rather than relying on a delete test noticing.
    """

    async def test_foreign_keys_are_enforced_on_every_connection(self):
        from sqlalchemy import text

        from backend.config import settings
        from backend.db import get_session_factory

        if not settings.is_sqlite:
            pytest.skip("Postgres enforces foreign keys itself")

        factory = get_session_factory()
        # Several separate sessions, so the pool hands out more than one
        # underlying connection.
        for _ in range(5):
            async with factory() as session:
                enforced = (
                    await session.execute(text("PRAGMA foreign_keys"))
                ).scalar()
                assert enforced == 1

    async def test_deleting_a_workflow_cascades_to_its_rows(self, db_session):
        from sqlalchemy import func, select

        from backend.models import NodeExecution

        workflow, execution = await _create_run(
            db_session, linear_graph(), {"topic": "x"}
        )
        await execution_service.run_execution(execution.id, workflow.graph)

        async with execution_service.session_scope() as session:
            assert (
                await session.execute(
                    select(func.count()).select_from(Execution)
                )
            ).scalar_one() == 1
            assert (
                await session.execute(
                    select(func.count()).select_from(NodeExecution)
                )
            ).scalar_one() > 0

        await workflow_service.delete_workflow(db_session, workflow.id)

        async with execution_service.session_scope() as session:
            executions = (
                await session.execute(select(func.count()).select_from(Execution))
            ).scalar_one()
            nodes = (
                await session.execute(
                    select(func.count()).select_from(NodeExecution)
                )
            ).scalar_one()
        assert executions == 0, "executions were orphaned by the workflow delete"
        assert nodes == 0, "node_executions were orphaned by the workflow delete"
