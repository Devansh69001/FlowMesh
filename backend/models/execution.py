"""Execution and per-node execution records.

Execution state is persisted as it happens, not at the end, so a crash mid
run leaves a truthful record (``RUNNING`` nodes with a start time and no end
time) instead of losing the run entirely.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any

from sqlalchemy import Boolean, ForeignKey, Integer, String, Text, text
from sqlalchemy.orm import Mapped, mapped_column, relationship

from backend.enums import ExecutionStatus, NodeStatus
from backend.models.base import Base, JSONType, TimestampType, id_column, utcnow


class Execution(Base):
    __tablename__ = "executions"

    id: Mapped[str] = id_column()
    workflow_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("workflows.id", ondelete="CASCADE"), index=True
    )
    #: Which revision of the workflow this run used.
    workflow_version: Mapped[int] = mapped_column(Integer, default=1, nullable=False)
    workflow_name: Mapped[str] = mapped_column(String(200), default="", nullable=False)

    status: Mapped[str] = mapped_column(
        String(16), default=str(ExecutionStatus.QUEUED), nullable=False, index=True
    )
    trigger_input: Mapped[dict[str, Any] | None] = mapped_column(JSONType, nullable=True)
    output: Mapped[Any | None] = mapped_column(JSONType, nullable=True)
    error: Mapped[str | None] = mapped_column(Text, nullable=True)
    error_category: Mapped[str | None] = mapped_column(String(32), nullable=True)
    failed_node_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    #: Aggregated counters (node statuses, attempts, token usage).
    metrics: Mapped[dict[str, Any] | None] = mapped_column(JSONType, nullable=True)
    #: A frozen copy of the graph as it was when the run started, so the
    #: execution log stays readable after the workflow is edited.
    graph_snapshot: Mapped[dict[str, Any] | None] = mapped_column(
        JSONType, nullable=True
    )
    #: Durable cancellation signal. The in-process registry is faster, but it
    #: only reaches runs owned by this worker; this column is what makes a
    #: cancel work when the request lands on a different one. The worker
    #: executing the run polls it and tears the run down.
    cancel_requested: Mapped[bool] = mapped_column(
        Boolean, default=False, nullable=False, server_default=text("0")
    )

    created_at: Mapped[datetime] = mapped_column(
        TimestampType, default=utcnow, nullable=False, index=True
    )
    started_at: Mapped[datetime | None] = mapped_column(TimestampType, nullable=True)
    finished_at: Mapped[datetime | None] = mapped_column(TimestampType, nullable=True)
    duration_ms: Mapped[int | None] = mapped_column(Integer, nullable=True)

    workflow: Mapped[Workflow] = relationship(  # noqa: F821
        back_populates="executions"
    )
    node_executions: Mapped[list[NodeExecution]] = relationship(
        back_populates="execution",
        cascade="all, delete-orphan",
        passive_deletes=True,
        order_by="NodeExecution.sequence",
    )

    def __repr__(self) -> str:  # pragma: no cover - debugging aid
        return f"<Execution {self.id} {self.status}>"


class NodeExecution(Base):
    """One row per node per run -- the execution log the UI renders."""

    __tablename__ = "node_executions"

    id: Mapped[str] = id_column()
    execution_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("executions.id", ondelete="CASCADE"), index=True
    )
    #: Stable ordering for display (insertion order of the graph).
    sequence: Mapped[int] = mapped_column(Integer, default=0, nullable=False)

    node_id: Mapped[str] = mapped_column(String(64), nullable=False)
    node_type: Mapped[str] = mapped_column(String(32), nullable=False, index=True)
    name: Mapped[str] = mapped_column(String(200), default="", nullable=False)

    status: Mapped[str] = mapped_column(
        String(16), default=str(NodeStatus.QUEUED), nullable=False, index=True
    )
    attempts: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    max_attempts: Mapped[int] = mapped_column(Integer, default=1, nullable=False)

    started_at: Mapped[datetime | None] = mapped_column(TimestampType, nullable=True)
    finished_at: Mapped[datetime | None] = mapped_column(TimestampType, nullable=True)
    duration_ms: Mapped[int | None] = mapped_column(Integer, nullable=True)

    #: Truncated and secret-redacted. The full output is never persisted.
    output_summary: Mapped[Any | None] = mapped_column(JSONType, nullable=True)
    error: Mapped[str | None] = mapped_column(Text, nullable=True)
    error_category: Mapped[str | None] = mapped_column(String(32), nullable=True)
    token_usage: Mapped[dict[str, Any] | None] = mapped_column(JSONType, nullable=True)
    branch: Mapped[str | None] = mapped_column(String(16), nullable=True)
    logs: Mapped[list[str] | None] = mapped_column(JSONType, nullable=True)

    execution: Mapped[Execution] = relationship(back_populates="node_executions")

    def __repr__(self) -> str:  # pragma: no cover - debugging aid
        return f"<NodeExecution {self.node_id} {self.status}>"
