"""Running workflows and persisting what happened.

The engine itself has no database dependency.  This module supplies the
:class:`DatabaseRecorder` the engine calls as it progresses, owns the
in-memory registry of live runs (so they can be cancelled), and reads the
history back out.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy import desc, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from backend.db import session_scope
from backend.engine.context import NodeRecord
from backend.engine.executor import ExecutionOutcome, WorkflowExecutor
from backend.enums import ExecutionStatus, NodeStatus
from backend.models import Execution, NodeExecution, Workflow
from backend.models.base import new_id, utcnow
from backend.schemas.workflow import WorkflowGraph

logger = logging.getLogger("flowmesh.execution")

#: How often a running worker checks the durable cancel flag. The ceiling
#: on cross-worker cancel latency; same-worker cancels are immediate.
CANCEL_POLL_SECONDS = 1.0


class ExecutionNotFound(Exception):
    def __init__(self, execution_id: str) -> None:
        super().__init__(f"execution '{execution_id}' not found")
        self.execution_id = execution_id


# --------------------------------------------------------------------------
# Live-run registry
# --------------------------------------------------------------------------
class ExecutionRegistry:
    """Tracks in-flight runs in this process so they can be cancelled.

    A single-process registry is the honest scope of this implementation: it
    cancels runs owned by *this* API worker.  Horizontal scale-out would move
    this to a shared queue -- see the limitations section of the README.
    """

    def __init__(self) -> None:
        self._runs: dict[str, WorkflowExecutor] = {}
        self._lock = asyncio.Lock()

    async def register(self, execution_id: str, executor: WorkflowExecutor) -> None:
        async with self._lock:
            self._runs[execution_id] = executor

    async def unregister(self, execution_id: str) -> None:
        async with self._lock:
            self._runs.pop(execution_id, None)

    async def cancel(self, execution_id: str) -> bool:
        async with self._lock:
            executor = self._runs.get(execution_id)
        if executor is None:
            return False
        executor.cancel()
        return True

    async def active_ids(self) -> list[str]:
        async with self._lock:
            return list(self._runs)


registry = ExecutionRegistry()


# --------------------------------------------------------------------------
# Recorder
# --------------------------------------------------------------------------
class DatabaseRecorder:
    """Persists execution state as the run progresses.

    Each write uses its own short session guarded by a lock: nodes complete
    concurrently, and a single shared AsyncSession is not safe under
    concurrent use.
    """

    def __init__(self, execution_id: str) -> None:
        self.execution_id = execution_id
        self._lock = asyncio.Lock()
        self._sequence: dict[str, int] = {}

    async def on_execution_status(
        self, status: ExecutionStatus, *, detail: str | None = None
    ) -> None:
        async with self._lock:
            try:
                async with session_scope() as session:
                    execution = await session.get(Execution, self.execution_id)
                    if execution is None:
                        return
                    execution.status = str(status)
                    if status is ExecutionStatus.RUNNING and not execution.started_at:
                        execution.started_at = utcnow()
            except Exception:
                logger.exception(
                    "failed to persist status %s for execution %s",
                    status,
                    self.execution_id,
                )

    async def on_node_update(self, record: NodeRecord) -> None:
        async with self._lock:
            try:
                async with session_scope() as session:
                    statement = select(NodeExecution).where(
                        NodeExecution.execution_id == self.execution_id,
                        NodeExecution.node_id == record.node_id,
                    )
                    row = (await session.execute(statement)).scalar_one_or_none()
                    if row is None:
                        row = NodeExecution(
                            id=new_id(),
                            execution_id=self.execution_id,
                            node_id=record.node_id,
                            sequence=self._sequence.setdefault(
                                record.node_id, len(self._sequence)
                            ),
                        )
                        session.add(row)
                    _apply_record(row, record)
            except Exception:
                logger.exception(
                    "failed to persist node %s of execution %s",
                    record.node_id,
                    self.execution_id,
                )


def _apply_record(row: NodeExecution, record: NodeRecord) -> None:
    row.node_type = record.node_type
    row.name = record.name
    row.status = str(record.status)
    row.attempts = record.attempts
    row.max_attempts = record.max_attempts
    row.started_at = record.started_at
    row.finished_at = record.finished_at
    row.duration_ms = record.duration_ms
    row.output_summary = record.output_summary
    row.error = record.error
    row.error_category = str(record.error_category) if record.error_category else None
    row.token_usage = record.token_usage
    row.branch = record.branch
    row.logs = record.logs[-50:]


# --------------------------------------------------------------------------
# Running
# --------------------------------------------------------------------------
async def create_execution(
    session: AsyncSession, workflow: Workflow, trigger_input: Any
) -> Execution:
    """Insert a QUEUED execution plus one placeholder row per node."""
    execution = Execution(
        id=new_id(),
        workflow_id=workflow.id,
        workflow_version=workflow.version,
        workflow_name=workflow.name,
        status=str(ExecutionStatus.QUEUED),
        trigger_input=trigger_input,
        graph_snapshot=workflow.graph,
    )
    session.add(execution)

    for index, node in enumerate(workflow.graph.get("nodes", [])):
        session.add(
            NodeExecution(
                id=new_id(),
                execution_id=execution.id,
                sequence=index,
                node_id=str(node.get("id", f"node-{index}")),
                node_type=str(node.get("type", "unknown")),
                name=str(node.get("name") or node.get("id") or ""),
                status=str(NodeStatus.QUEUED),
                max_attempts=int(
                    (node.get("retry") or {}).get("max_attempts", 1) or 1
                ),
            )
        )

    await session.commit()
    await session.refresh(execution)
    return execution


async def run_execution(execution_id: str, graph_document: dict[str, Any]) -> ExecutionOutcome:
    """Execute a queued run to completion and persist the outcome."""
    graph = WorkflowGraph.model_validate(graph_document)

    async with session_scope() as session:
        execution = await session.get(Execution, execution_id)
        if execution is None:
            raise ExecutionNotFound(execution_id)
        workflow_id = execution.workflow_id
        trigger_input = execution.trigger_input

    executor = WorkflowExecutor(
        graph,
        execution_id=execution_id,
        workflow_id=workflow_id,
        recorder=DatabaseRecorder(execution_id),
    )
    await registry.register(execution_id, executor)

    # Watch the durable flag so a cancel issued against a *different* worker
    # still stops this run. The in-process registry remains the fast path.
    watcher = asyncio.create_task(
        _watch_for_cancellation(execution_id, executor),
        name=f"cancel-watch:{execution_id}",
    )

    try:
        outcome = await executor.run(trigger_input)
    except Exception as exc:
        logger.exception("execution %s crashed", execution_id)
        await _finalise_crash(execution_id, exc)
        raise
    finally:
        watcher.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await watcher
        await registry.unregister(execution_id)

    await _persist_outcome(execution_id, outcome)
    return outcome


async def _watch_for_cancellation(
    execution_id: str, executor: WorkflowExecutor
) -> None:
    """Poll the durable cancel flag until the run is torn down.

    Polling rather than listening keeps this portable across SQLite and
    Postgres; the interval is the worst-case extra latency a cross-worker
    cancel adds, on top of the engine's own near-instant teardown.
    """
    while True:
        await asyncio.sleep(CANCEL_POLL_SECONDS)
        try:
            async with session_scope() as session:
                requested = (
                    await session.execute(
                        select(Execution.cancel_requested).where(
                            Execution.id == execution_id
                        )
                    )
                ).scalar_one_or_none()
        except Exception:
            logger.debug("cancel poll failed for %s", execution_id, exc_info=True)
            continue

        if requested is None:
            # The execution row is gone (workflow deleted mid-run); stop.
            executor.cancel()
            return
        if requested:
            logger.info("execution %s cancelled via the durable flag", execution_id)
            executor.cancel()
            return


async def _persist_outcome(execution_id: str, outcome: ExecutionOutcome) -> None:
    async with session_scope() as session:
        execution = await session.get(Execution, execution_id)
        if execution is None:  # pragma: no cover - deleted mid-run
            return
        execution.status = str(outcome.status)
        execution.output = outcome.output
        execution.error = outcome.error
        execution.error_category = (
            str(outcome.error_category) if outcome.error_category else None
        )
        execution.failed_node_id = outcome.failed_node_id
        execution.metrics = outcome.metrics
        execution.started_at = outcome.started_at
        execution.finished_at = outcome.finished_at
        execution.duration_ms = outcome.duration_ms

        # Reconcile node rows from the engine's own records: the incremental
        # updates can lag behind the final state of a cancelled run.
        rows = (
            (
                await session.execute(
                    select(NodeExecution).where(
                        NodeExecution.execution_id == execution_id
                    )
                )
            )
            .scalars()
            .all()
        )
        by_node = {row.node_id: row for row in rows}
        for index, record in enumerate(outcome.node_records):
            row = by_node.get(record["node_id"])
            if row is None:
                row = NodeExecution(
                    id=new_id(),
                    execution_id=execution_id,
                    sequence=index,
                    node_id=record["node_id"],
                )
                session.add(row)
            row.node_type = record["node_type"]
            row.name = record["name"]
            row.status = record["status"]
            row.attempts = record["attempts"]
            row.max_attempts = record["max_attempts"]
            row.started_at = _parse_dt(record["started_at"])
            row.finished_at = _parse_dt(record["finished_at"])
            row.duration_ms = record["duration_ms"]
            row.output_summary = record["output_summary"]
            row.error = record["error"]
            row.error_category = record["error_category"]
            row.token_usage = record["token_usage"]
            row.branch = record["branch"]
            row.logs = record["logs"]


async def _finalise_crash(execution_id: str, exc: BaseException) -> None:
    async with session_scope() as session:
        execution = await session.get(Execution, execution_id)
        if execution is None:
            return
        execution.status = str(ExecutionStatus.FAILED)
        execution.error = f"engine error: {type(exc).__name__}: {exc}"[:2000]
        execution.error_category = "internal"
        execution.finished_at = utcnow()


def _parse_dt(value: str | None) -> datetime | None:
    if not value:
        return None
    try:
        return datetime.fromisoformat(value)
    except ValueError:  # pragma: no cover - defensive
        return None


async def cancel_execution(session: AsyncSession, execution_id: str) -> Execution:
    """Signal a running execution to stop.

    Cancellation is cooperative: the engine checks the flag before each node
    and at every wait point, so an in-flight node finishes or is torn down
    rather than being killed mid-write.
    """
    execution = await session.get(Execution, execution_id)
    if execution is None:
        raise ExecutionNotFound(execution_id)

    # The run is written through the engine's own sessions, so this one may
    # still hold a pre-run snapshot. Without re-reading, cancelling an
    # already-finished run would overwrite COMPLETED with CANCELLED.
    await session.refresh(execution)

    status = ExecutionStatus(execution.status)
    if status.is_terminal:
        return execution

    # Record the intent durably first. Whichever worker owns the run polls
    # this flag, so the cancel lands even when this request did not reach
    # the process executing it.
    execution.cancel_requested = True
    await session.commit()

    # Fast path: if this worker owns the run, stop it now rather than waiting
    # for the next poll.
    signalled = await registry.cancel(execution_id)

    if not signalled and status is ExecutionStatus.QUEUED:
        # Nothing has picked it up yet, so no worker will ever observe the
        # flag; finalise it here instead of leaving it dangling.
        execution.status = str(ExecutionStatus.CANCELLED)
        execution.error = "cancelled before the run started"
        execution.finished_at = utcnow()
        await session.commit()

    await session.refresh(execution)
    return execution


# --------------------------------------------------------------------------
# Reading history
# --------------------------------------------------------------------------
async def get_execution(session: AsyncSession, execution_id: str) -> Execution:
    statement = (
        select(Execution)
        .where(Execution.id == execution_id)
        .options(selectinload(Execution.node_executions))
        # The engine records progress through its own sessions, so the caller's
        # identity map may hold a stale row. populate_existing() refreshes it
        # in place instead of handing back a pre-run snapshot -- and unlike
        # expire_all() it keeps the eagerly loaded log rows attached.
        .execution_options(populate_existing=True)
    )
    execution = (await session.execute(statement)).scalar_one_or_none()
    if execution is None:
        raise ExecutionNotFound(execution_id)
    return execution


async def list_executions(
    session: AsyncSession,
    *,
    workflow_id: str | None = None,
    status: ExecutionStatus | None = None,
    limit: int = 50,
    offset: int = 0,
    since_days: int | None = None,
) -> list[Execution]:
    statement = select(Execution).order_by(desc(Execution.created_at))
    if workflow_id:
        statement = statement.where(Execution.workflow_id == workflow_id)
    if status:
        statement = statement.where(Execution.status == str(status))
    if since_days:
        cutoff = datetime.now(UTC) - timedelta(days=since_days)
        statement = statement.where(Execution.created_at >= cutoff)
    statement = statement.limit(min(limit, 200)).offset(offset).execution_options(
        populate_existing=True
    )
    return list((await session.execute(statement)).scalars().all())
