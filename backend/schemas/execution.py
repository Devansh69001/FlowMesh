"""API shapes for executions, the execution log and dashboard metrics."""

from __future__ import annotations

from datetime import datetime
from typing import Any

from pydantic import BaseModel, ConfigDict, Field, field_validator

from backend.enums import ErrorCategory, ExecutionStatus, NodeStatus


class ExecuteRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    #: The trigger payload handed to the input node.
    input: Any = None
    #: When false the API returns immediately with a QUEUED execution the
    #: client can poll; when true it waits for the run to finish.
    wait: bool = True


class NodeExecutionRead(BaseModel):
    """One row of the execution log. Contains no secrets and no full outputs."""

    model_config = ConfigDict(from_attributes=True)

    node_id: str
    node_type: str
    name: str
    status: NodeStatus
    attempts: int = 0
    max_attempts: int = 1
    started_at: datetime | None = None
    finished_at: datetime | None = None
    duration_ms: int | None = None
    output_summary: Any = None
    error: str | None = None
    error_category: ErrorCategory | None = None
    token_usage: dict[str, Any] | None = None
    branch: str | None = None
    logs: list[str] = Field(default_factory=list)

    @field_validator("logs", mode="before")
    @classmethod
    def _null_logs_to_empty(cls, value):
        # Placeholder rows are inserted before a node runs, so logs is NULL.
        return value or []


class ExecutionRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: str
    workflow_id: str
    workflow_name: str
    workflow_version: int
    status: ExecutionStatus
    trigger_input: Any = None
    output: Any = None
    error: str | None = None
    error_category: ErrorCategory | None = None
    failed_node_id: str | None = None
    metrics: dict[str, Any] | None = None
    created_at: datetime
    started_at: datetime | None = None
    finished_at: datetime | None = None
    duration_ms: int | None = None
    node_executions: list[NodeExecutionRead] = Field(default_factory=list)


class ExecutionSummary(BaseModel):
    """List-view row; omits payloads so history pages stay small."""

    model_config = ConfigDict(from_attributes=True)

    id: str
    workflow_id: str
    workflow_name: str
    status: ExecutionStatus
    error_category: ErrorCategory | None = None
    failed_node_id: str | None = None
    created_at: datetime
    duration_ms: int | None = None


class NodeFailureStat(BaseModel):
    node_id: str
    node_type: str
    name: str
    workflow_id: str
    failures: int
    last_error: str | None = None
    last_category: ErrorCategory | None = None


class DashboardMetrics(BaseModel):
    """Everything the monitoring dashboard needs, in one request.

    Every figure is computed from persisted execution rows.  When there is no
    data a field is ``null`` rather than ``0`` so the UI can say "no runs
    yet" instead of implying a real zero.
    """

    workflows_total: int = 0
    executions_total: int = 0
    executions_window: int = 0
    window_days: int = 30

    completed: int = 0
    failed: int = 0
    cancelled: int = 0
    running: int = 0

    success_rate: float | None = None
    failure_rate: float | None = None
    avg_duration_ms: float | None = None
    p95_duration_ms: float | None = None

    node_executions_total: int = 0
    node_success_rate: float | None = None
    retry_rate: float | None = None
    nodes_retried: int = 0

    failure_categories: dict[str, int] = Field(default_factory=dict)
    top_node_failures: list[NodeFailureStat] = Field(default_factory=list)
    executions_by_day: list[dict[str, Any]] = Field(default_factory=list)
    recent_executions: list[ExecutionSummary] = Field(default_factory=list)

    llm_calls: int = 0
    token_usage: dict[str, Any] = Field(default_factory=dict)
    #: True when every counted LLM call reported usage itself; False when any
    #: figure is a local estimate.
    token_usage_reported: bool | None = None


class WorkflowStats(BaseModel):
    """Per-workflow rollup shown on the workflow card."""

    workflow_id: str
    executions: int = 0
    completed: int = 0
    failed: int = 0
    success_rate: float | None = None
    avg_duration_ms: float | None = None
    last_run_at: datetime | None = None
    last_status: ExecutionStatus | None = None
