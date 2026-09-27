"""Per-run execution state.

The context is the only mutable thing the engine passes around.  It owns:

* the trigger payload and every node output produced so far,
* one :class:`NodeRecord` per node (the execution log the UI renders),
* the cancellation flag,
* the set of secret values seen this run, so every persisted field can be
  scrubbed before it is written or returned.
"""

from __future__ import annotations

import asyncio
import json
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any

from backend.config import settings
from backend.engine.errors import ExecutionCancelled
from backend.enums import ErrorCategory, NodeStatus
from backend.schemas.workflow import NodeDefinition, WorkflowGraph
from backend.services.secrets import get_secret, redact

MAX_SUMMARY_CHARS = 600


def utcnow() -> datetime:
    return datetime.now(UTC)


@dataclass
class NodeRecord:
    """Everything the execution log shows for a single node."""

    node_id: str
    node_type: str
    name: str
    status: NodeStatus = NodeStatus.QUEUED
    attempts: int = 0
    max_attempts: int = 1
    started_at: datetime | None = None
    finished_at: datetime | None = None
    duration_ms: int | None = None
    output_summary: Any = None
    error: str | None = None
    error_category: ErrorCategory | None = None
    token_usage: dict[str, Any] | None = None
    #: Which branch a condition node took, for the UI to highlight.
    branch: str | None = None
    logs: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "node_id": self.node_id,
            "node_type": self.node_type,
            "name": self.name,
            "status": str(self.status),
            "attempts": self.attempts,
            "max_attempts": self.max_attempts,
            "started_at": self.started_at.isoformat() if self.started_at else None,
            "finished_at": self.finished_at.isoformat() if self.finished_at else None,
            "duration_ms": self.duration_ms,
            "output_summary": self.output_summary,
            "error": self.error,
            "error_category": (
                str(self.error_category) if self.error_category else None
            ),
            "token_usage": self.token_usage,
            "branch": self.branch,
            "logs": self.logs[-50:],
        }


class ExecutionContext:
    """Mutable state for one workflow run."""

    def __init__(
        self,
        *,
        execution_id: str,
        workflow_id: str,
        graph: WorkflowGraph,
        trigger_input: Any,
    ) -> None:
        self.execution_id = execution_id
        self.workflow_id = workflow_id
        self.graph = graph
        self.trigger_input = trigger_input if trigger_input is not None else {}
        self.node_outputs: dict[str, Any] = {}
        self.records: dict[str, NodeRecord] = {}
        self.cancel_event = asyncio.Event()
        self.started_at = utcnow()
        self.secret_values: set[str] = set()
        self.final_output: Any = None
        self._lock = asyncio.Lock()

        for node in graph.nodes:
            self.records[node.id] = NodeRecord(
                node_id=node.id,
                node_type=str(node.type),
                name=node.name,
                max_attempts=node.retry.max_attempts,
            )

    # -- cancellation -----------------------------------------------------
    def cancel(self) -> None:
        self.cancel_event.set()

    @property
    def cancelled(self) -> bool:
        return self.cancel_event.is_set()

    def raise_if_cancelled(self) -> None:
        if self.cancelled:
            raise ExecutionCancelled("execution was cancelled")

    # -- secrets ----------------------------------------------------------
    def secret_lookup(self, name: str) -> str:
        value = get_secret(name)
        self.secret_values.add(value)
        return value

    def scrub(self, value: Any) -> Any:
        return redact(value, self.secret_values)

    # -- outputs ----------------------------------------------------------
    def record_output(self, node_id: str, output: Any) -> None:
        self.node_outputs[node_id] = output

    def resolver(self):
        from backend.engine.templating import ReferenceResolver

        return ReferenceResolver(
            trigger_input=self.trigger_input,
            node_outputs=self.node_outputs,
            secret_lookup=self.secret_lookup,
        )

    def resolve_config(self, node: NodeDefinition) -> dict[str, Any]:
        """Resolve every template in a node's config just before it runs."""
        resolver = self.resolver()
        resolved = resolver.resolve(node.config)
        self.secret_values |= resolver.used_secret_values
        return resolved

    # -- logging ----------------------------------------------------------
    def log(self, node_id: str, message: str) -> None:
        record = self.records.get(node_id)
        if record is not None:
            record.logs.append(f"{utcnow().isoformat()} {self.scrub(message)}")

    def summarise(self, value: Any) -> Any:
        """Shrink an output to something safe and cheap to persist."""
        scrubbed = self.scrub(value)
        return _truncate(scrubbed)

    def execution_log(self) -> list[dict[str, Any]]:
        return [r.to_dict() for r in self.records.values()]

    def elapsed_ms(self) -> int:
        return int((utcnow() - self.started_at).total_seconds() * 1000)


def _truncate(value: Any, depth: int = 0) -> Any:
    """Bound the size of a persisted output without destroying its shape."""
    if depth > 6:
        return "<nested>"
    if isinstance(value, str):
        if len(value) > MAX_SUMMARY_CHARS:
            return value[:MAX_SUMMARY_CHARS] + f"... (+{len(value) - MAX_SUMMARY_CHARS} chars)"
        return value
    if isinstance(value, dict):
        out: dict[str, Any] = {}
        for index, (key, item) in enumerate(value.items()):
            if index >= 40:
                out["__truncated__"] = f"+{len(value) - 40} more keys"
                break
            out[str(key)] = _truncate(item, depth + 1)
        return out
    if isinstance(value, list):
        head = [_truncate(v, depth + 1) for v in value[:20]]
        if len(value) > 20:
            head.append(f"... (+{len(value) - 20} more items)")
        return head
    if isinstance(value, (int, float, bool)) or value is None:
        return value
    return _truncate(str(value), depth + 1)


def enforce_output_size(node_id: str, value: Any) -> Any:
    """Reject outputs that would blow up the database."""
    try:
        encoded = json.dumps(value, default=str)
    except (TypeError, ValueError):
        return value
    if len(encoded) > settings.max_output_bytes:
        from backend.engine.errors import NodeExecutionError

        raise NodeExecutionError(
            f"node '{node_id}' produced {len(encoded)} bytes, which exceeds the "
            f"{settings.max_output_bytes} byte limit",
            details={"bytes": len(encoded)},
        )
    return value
