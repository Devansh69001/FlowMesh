"""The execution engine.

Scheduling model
----------------
The engine is *edge-driven*, not layer-driven.  Every edge carries one of
three states -- undetermined, active, inactive -- and a node becomes runnable
when all of its incoming edges are determined:

* at least one incoming edge is **active**  -> run the node,
* every incoming edge is **inactive**       -> mark the node ``SKIPPED``.

A condition node determines its own outgoing edges by branch: the edges on
the taken handle become active, the others inactive.  Skips therefore
propagate transitively, which is what makes ``Condition -> {A, B} -> Join``
behave correctly: the join still fires as soon as the taken side lands,
instead of deadlocking on a branch that will never run.

Runnable nodes execute concurrently under a semaphore
(``settings.max_parallelism``).  Each node gets its own timeout and its own
retry loop; the whole run gets an outer timeout.  Cancellation is a single
event that every wait point observes.
"""

from __future__ import annotations

import asyncio
from collections import defaultdict
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Protocol

from backend.engine.context import (
    ExecutionContext,
    NodeRecord,
    enforce_output_size,
    utcnow,
)
from backend.engine.errors import (
    ExecutionCancelled,
    FlowMeshError,
    NodeExecutionError,
    NodeTimeoutError,
    WorkflowValidationError,
)
from backend.engine.graph import WorkflowGraphAnalyzer
from backend.enums import ErrorCategory, ExecutionStatus, NodeStatus
from backend.nodes import NodeInput, require_handler
from backend.schemas.workflow import NodeDefinition, WorkflowGraph

UNDETERMINED = None


class ExecutionRecorder(Protocol):
    """Hook for persisting state as the run progresses.

    The engine never imports the database; a recorder is injected.  That
    keeps the engine unit-testable with no I/O at all.
    """

    async def on_execution_status(
        self, status: ExecutionStatus, *, detail: str | None = None
    ) -> None: ...

    async def on_node_update(self, record: NodeRecord) -> None: ...


class NullRecorder:
    async def on_execution_status(
        self, status: ExecutionStatus, *, detail: str | None = None
    ) -> None:
        return None

    async def on_node_update(self, record: NodeRecord) -> None:
        return None


@dataclass
class ExecutionOutcome:
    status: ExecutionStatus
    output: Any = None
    error: str | None = None
    error_category: ErrorCategory | None = None
    failed_node_id: str | None = None
    started_at: datetime | None = None
    finished_at: datetime | None = None
    duration_ms: int = 0
    node_records: list[dict[str, Any]] = field(default_factory=list)
    metrics: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {
            "status": str(self.status),
            "output": self.output,
            "error": self.error,
            "error_category": (
                str(self.error_category) if self.error_category else None
            ),
            "failed_node_id": self.failed_node_id,
            "started_at": self.started_at.isoformat() if self.started_at else None,
            "finished_at": self.finished_at.isoformat() if self.finished_at else None,
            "duration_ms": self.duration_ms,
            "node_records": self.node_records,
            "metrics": self.metrics,
        }


class WorkflowExecutor:
    """Runs one workflow document, once."""

    def __init__(
        self,
        graph: WorkflowGraph,
        *,
        execution_id: str,
        workflow_id: str = "",
        recorder: ExecutionRecorder | None = None,
    ) -> None:
        self.graph = graph
        self.execution_id = execution_id
        self.workflow_id = workflow_id
        self.recorder: ExecutionRecorder = recorder or NullRecorder()
        self.analyzer = WorkflowGraphAnalyzer(graph)
        self.context: ExecutionContext | None = None

        self._edge_state: dict[str, bool | None] = {}
        self._resolved: set[str] = set()
        self._failure: tuple[str, FlowMeshError] | None = None

    # -- public API -------------------------------------------------------
    async def run(self, trigger_input: Any = None) -> ExecutionOutcome:
        started_at = utcnow()

        validation = self.analyzer.validate()
        if not validation.valid:
            messages = "; ".join(i.message for i in validation.errors[:5])
            await self.recorder.on_execution_status(
                ExecutionStatus.FAILED, detail="validation failed"
            )
            return ExecutionOutcome(
                status=ExecutionStatus.FAILED,
                error=f"workflow validation failed: {messages}",
                error_category=ErrorCategory.VALIDATION,
                started_at=started_at,
                finished_at=utcnow(),
                duration_ms=0,
                metrics={
                    "validation_errors": [i.model_dump() for i in validation.errors]
                },
            )

        context = ExecutionContext(
            execution_id=self.execution_id,
            workflow_id=self.workflow_id,
            graph=self.graph,
            trigger_input=trigger_input,
        )
        self.context = context
        self._edge_state = {edge.id: UNDETERMINED for edge in self.graph.edges}

        await self.recorder.on_execution_status(ExecutionStatus.RUNNING)

        timeout = self.graph.settings.execution_timeout_seconds
        try:
            await asyncio.wait_for(self._drive(context), timeout=timeout)
            status = ExecutionStatus.COMPLETED
            error: str | None = None
            category: ErrorCategory | None = None
            failed_node: str | None = None
        except TimeoutError:
            status = ExecutionStatus.FAILED
            error = f"workflow exceeded its {timeout}s execution timeout"
            category = ErrorCategory.TIMEOUT
            failed_node = None
            context.cancel()
            self._mark_unfinished(context, NodeStatus.CANCELLED, "workflow timed out")
        except ExecutionCancelled:
            status = ExecutionStatus.CANCELLED
            error = "execution was cancelled"
            category = ErrorCategory.CANCELLED
            failed_node = None
            self._mark_unfinished(context, NodeStatus.CANCELLED, "run cancelled")
        else:
            if self._failure is not None:
                failed_node, exc = self._failure
                status = ExecutionStatus.FAILED
                error = f"node '{failed_node}' failed: {exc.message}"
                category = exc.category
                # Nodes that never got their turn because the run aborted.
                self._mark_unfinished(
                    context, NodeStatus.CANCELLED, "run aborted by an upstream failure"
                )

        if self._failure is not None and status is ExecutionStatus.COMPLETED:
            # Defensive: _drive should have surfaced this already.
            failed_node, exc = self._failure
            status = ExecutionStatus.FAILED
            error = f"node '{failed_node}' failed: {exc.message}"
            category = exc.category

        finished_at = utcnow()
        output = self._collect_output(context) if status is ExecutionStatus.COMPLETED else None

        outcome = ExecutionOutcome(
            status=status,
            output=context.scrub(output),
            error=context.scrub(error) if error else None,
            error_category=category,
            failed_node_id=failed_node,
            started_at=started_at,
            finished_at=finished_at,
            duration_ms=int((finished_at - started_at).total_seconds() * 1000),
            node_records=context.execution_log(),
            metrics=self._metrics(context),
        )
        await self.recorder.on_execution_status(status, detail=outcome.error)
        return outcome

    def cancel(self) -> None:
        if self.context is not None:
            self.context.cancel()

    # -- scheduling -------------------------------------------------------
    async def _drive(self, context: ExecutionContext) -> None:
        semaphore = asyncio.Semaphore(self.graph.settings.max_parallelism)
        running: dict[str, asyncio.Task[None]] = {}

        while True:
            if context.cancelled:
                for task in running.values():
                    task.cancel()
                if running:
                    await asyncio.gather(*running.values(), return_exceptions=True)
                raise ExecutionCancelled("execution was cancelled")

            if self._failure is not None and self.graph.settings.fail_fast:
                # Let in-flight nodes finish rather than leaving half-written
                # records, but schedule nothing new.
                if running:
                    await asyncio.gather(*running.values(), return_exceptions=True)
                    running.clear()
                break

            ready = self._ready_nodes()

            # Skips are cheap and unblock more work, so apply them first.
            progressed = False
            for node_id, runnable in ready:
                if not runnable:
                    self._skip(context, node_id)
                    progressed = True
            if progressed:
                continue

            runnable_ids = [node_id for node_id, runnable in ready if runnable]
            for node_id in runnable_ids:
                if node_id in running:
                    continue
                node = self.analyzer.nodes[node_id]
                running[node_id] = asyncio.create_task(
                    self._run_with_semaphore(semaphore, context, node),
                    name=f"{self.execution_id}:{node_id}",
                )

            if not running:
                break

            # Race the in-flight nodes against the cancel flag. Without the
            # cancel waiter in this set, a cancel issued while a slow node is
            # mid-call would not be observed until that node finished on its
            # own -- which is exactly when a user most wants to stop a run.
            cancel_waiter = asyncio.create_task(
                context.cancel_event.wait(), name=f"{self.execution_id}:__cancel__"
            )
            try:
                done, _ = await asyncio.wait(
                    [*running.values(), cancel_waiter],
                    return_when=asyncio.FIRST_COMPLETED,
                )
            finally:
                if not cancel_waiter.done():
                    cancel_waiter.cancel()

            if cancel_waiter in done:
                for task in running.values():
                    task.cancel()
                await asyncio.gather(*running.values(), return_exceptions=True)
                raise ExecutionCancelled("execution was cancelled")

            for task in done:
                if task is cancel_waiter:
                    continue
                node_id = task.get_name().rsplit(":", 1)[-1]
                running.pop(node_id, None)
                exc = task.exception()
                if exc is not None and not isinstance(exc, asyncio.CancelledError):
                    raise exc

    def _ready_nodes(self) -> list[tuple[str, bool]]:
        """Nodes whose incoming edges are all determined.

        Returns ``(node_id, runnable)`` where ``runnable`` is False when every
        incoming edge turned out inactive (the node is skipped).
        """
        ready: list[tuple[str, bool]] = []
        for node_id in self.analyzer.nodes:
            if node_id in self._resolved:
                continue
            incoming = self.analyzer.incoming[node_id]
            if not incoming:
                ready.append((node_id, True))
                continue
            states = [self._edge_state.get(e.id, UNDETERMINED) for e in incoming]
            if any(state is UNDETERMINED for state in states):
                continue
            ready.append((node_id, any(states)))
        return ready

    async def _run_with_semaphore(
        self,
        semaphore: asyncio.Semaphore,
        context: ExecutionContext,
        node: NodeDefinition,
    ) -> None:
        async with semaphore:
            await self._execute_node(context, node)

    # -- node execution ---------------------------------------------------
    async def _execute_node(
        self, context: ExecutionContext, node: NodeDefinition
    ) -> None:
        record = context.records[node.id]
        handler = require_handler(node.type)
        inputs = NodeInput(
            upstream=self._active_upstream(context, node.id),
            trigger=context.trigger_input,
        )

        record.status = NodeStatus.RUNNING
        record.started_at = utcnow()
        await self.recorder.on_node_update(record)

        policy = node.retry
        last_error: FlowMeshError | None = None

        for attempt in range(1, policy.max_attempts + 1):
            context.raise_if_cancelled()
            record.attempts = attempt

            try:
                resolved_config = context.resolve_config(node)
                result = await asyncio.wait_for(
                    handler.run(node, resolved_config, inputs, context),
                    timeout=node.effective_timeout,
                )
                output = enforce_output_size(node.id, result.output)

                context.record_output(node.id, output)
                record.status = NodeStatus.COMPLETED
                record.finished_at = utcnow()
                record.duration_ms = _duration_ms(record)
                record.output_summary = context.summarise(output)
                record.branch = result.branch
                record.token_usage = result.token_usage
                record.error = None
                record.error_category = None
                await self.recorder.on_node_update(record)

                self._resolve(node.id, branch=result.branch, active=True)
                return

            except asyncio.CancelledError:
                record.status = NodeStatus.CANCELLED
                record.finished_at = utcnow()
                record.duration_ms = _duration_ms(record)
                record.error = "cancelled"
                record.error_category = ErrorCategory.CANCELLED
                await self.recorder.on_node_update(record)
                raise

            except ExecutionCancelled:
                record.status = NodeStatus.CANCELLED
                record.finished_at = utcnow()
                record.duration_ms = _duration_ms(record)
                record.error = "cancelled"
                record.error_category = ErrorCategory.CANCELLED
                await self.recorder.on_node_update(record)
                raise

            except TimeoutError:
                last_error = NodeTimeoutError(
                    f"node '{node.id}' exceeded its {node.effective_timeout}s timeout",
                    details={"timeout_seconds": node.effective_timeout},
                )
            except FlowMeshError as exc:
                last_error = exc
            except Exception as exc:
                last_error = NodeExecutionError(
                    f"{type(exc).__name__}: {exc}",
                    details={"exception": type(exc).__name__},
                )

            should_retry = (
                attempt < policy.max_attempts
                and last_error.retryable
                and last_error.category in policy.retry_on
            )
            context.log(
                node.id,
                f"attempt {attempt}/{policy.max_attempts} failed "
                f"({last_error.category}): {last_error.message}",
            )

            if not should_retry:
                break

            delay = policy.delay_for(attempt)
            record.status = NodeStatus.WAITING
            await self.recorder.on_node_update(record)
            context.log(node.id, f"retrying in {delay:.2f}s")
            if delay > 0:
                try:
                    # Sleep, but wake immediately if the run is cancelled.
                    await asyncio.wait_for(context.cancel_event.wait(), timeout=delay)
                    raise ExecutionCancelled("execution was cancelled")
                except TimeoutError:
                    pass
            record.status = NodeStatus.RUNNING

        assert last_error is not None
        record.status = NodeStatus.FAILED
        record.finished_at = utcnow()
        record.duration_ms = _duration_ms(record)
        record.error = context.scrub(last_error.message)
        record.error_category = last_error.category
        await self.recorder.on_node_update(record)

        if node.continue_on_error:
            # The node failed but the graph carries on with a null output.
            context.log(
                node.id, "continue_on_error is set; downstream nodes will still run"
            )
            context.record_output(node.id, None)
            self._resolve(node.id, branch=None, active=True)
            return

        if self._failure is None:
            self._failure = (node.id, last_error)
        self._resolve(node.id, branch=None, active=False)

    def _skip(self, context: ExecutionContext, node_id: str) -> None:
        record = context.records[node_id]
        record.status = NodeStatus.SKIPPED
        record.started_at = record.started_at or utcnow()
        record.finished_at = utcnow()
        record.duration_ms = 0
        record.output_summary = None
        context.log(node_id, "skipped: no active incoming branch")
        self._resolve(node_id, branch=None, active=False)

    # -- edge bookkeeping -------------------------------------------------
    def _resolve(self, node_id: str, *, branch: str | None, active: bool) -> None:
        """Mark a node resolved and determine every edge leaving it."""
        self._resolved.add(node_id)
        for edge in self.analyzer.outgoing[node_id]:
            if not active:
                self._edge_state[edge.id] = False
            elif branch is None:
                self._edge_state[edge.id] = True
            else:
                self._edge_state[edge.id] = edge.source_handle == branch

    def _active_upstream(
        self, context: ExecutionContext, node_id: str
    ) -> dict[str, Any]:
        upstream: dict[str, Any] = {}
        for edge in self.analyzer.incoming[node_id]:
            if self._edge_state.get(edge.id) and edge.source in context.node_outputs:
                upstream[edge.source] = context.node_outputs[edge.source]
        return upstream

    # -- results ----------------------------------------------------------
    def _collect_output(self, context: ExecutionContext) -> Any:
        from backend.enums import NodeType

        completed_outputs = {
            node.id: context.node_outputs[node.id]
            for node in self.graph.nodes
            if node.type == NodeType.OUTPUT
            and context.records[node.id].status is NodeStatus.COMPLETED
        }
        if len(completed_outputs) == 1:
            return next(iter(completed_outputs.values()))
        if completed_outputs:
            return completed_outputs

        # No output node ran: fall back to the terminal nodes that did.
        terminal = {
            node_id: context.node_outputs[node_id]
            for node_id in self.analyzer.terminal_nodes()
            if node_id in context.node_outputs
        }
        if len(terminal) == 1:
            return next(iter(terminal.values()))
        return terminal or None

    def _metrics(self, context: ExecutionContext) -> dict[str, Any]:
        by_status: dict[str, int] = defaultdict(int)
        total_attempts = 0
        retried_nodes = 0
        prompt_tokens = completion_tokens = 0
        tokens_reported = True
        llm_calls = 0

        for record in context.records.values():
            by_status[str(record.status)] += 1
            total_attempts += record.attempts
            if record.attempts > 1:
                retried_nodes += 1
            if record.token_usage:
                llm_calls += 1
                prompt_tokens += int(record.token_usage.get("prompt_tokens", 0))
                completion_tokens += int(
                    record.token_usage.get("completion_tokens", 0)
                )
                tokens_reported = tokens_reported and bool(
                    record.token_usage.get("reported")
                )

        completed = by_status.get(str(NodeStatus.COMPLETED), 0)
        failed = by_status.get(str(NodeStatus.FAILED), 0)
        executed = completed + failed
        return {
            "nodes_total": len(context.records),
            "nodes_by_status": dict(by_status),
            "nodes_executed": executed,
            "node_success_rate": (completed / executed if executed else None),
            "total_attempts": total_attempts,
            "retried_nodes": retried_nodes,
            "retry_rate": (total_attempts - executed) / executed if executed else None,
            "llm_calls": llm_calls,
            "token_usage": {
                "prompt_tokens": prompt_tokens,
                "completion_tokens": completion_tokens,
                "total_tokens": prompt_tokens + completion_tokens,
                # False means at least one call's usage was estimated locally.
                "reported": tokens_reported if llm_calls else None,
            },
        }

    def _mark_unfinished(
        self, context: ExecutionContext, status: NodeStatus, reason: str
    ) -> None:
        for record in context.records.values():
            if not record.status.is_terminal:
                record.status = status
                record.finished_at = utcnow()
                record.duration_ms = _duration_ms(record)
                record.error = reason
                record.error_category = (
                    ErrorCategory.TIMEOUT
                    if status is NodeStatus.CANCELLED and "timed out" in reason
                    else ErrorCategory.CANCELLED
                )


def _duration_ms(record: NodeRecord) -> int:
    if not record.started_at or not record.finished_at:
        return 0
    return max(
        0, int((record.finished_at - record.started_at).total_seconds() * 1000)
    )


async def execute_graph(
    graph: WorkflowGraph,
    trigger_input: Any = None,
    *,
    execution_id: str = "local",
    workflow_id: str = "",
) -> ExecutionOutcome:
    """Convenience helper for tests, the CLI and the evaluation harness."""
    if not isinstance(graph, WorkflowGraph):
        raise WorkflowValidationError("execute_graph expects a WorkflowGraph")
    return await WorkflowExecutor(
        graph, execution_id=execution_id, workflow_id=workflow_id
    ).run(trigger_input)
