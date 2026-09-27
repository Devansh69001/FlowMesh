"""Dashboard and evaluation metrics.

Everything here is computed from persisted rows.  Nothing is invented: when
there are no executions in the window, rates come back as ``null`` so the UI
renders "no data" rather than a misleading 0%.
"""

from __future__ import annotations

from collections import Counter, defaultdict
from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from backend.enums import ExecutionStatus, NodeStatus
from backend.models import Execution, NodeExecution, Workflow
from backend.schemas.execution import (
    DashboardMetrics,
    ExecutionSummary,
    NodeFailureStat,
    WorkflowStats,
)


async def dashboard_metrics(
    session: AsyncSession, *, window_days: int = 30, recent_limit: int = 10
) -> DashboardMetrics:
    cutoff = datetime.now(UTC) - timedelta(days=window_days)

    workflows_total = int(
        (await session.execute(select(func.count()).select_from(Workflow))).scalar_one()
    )
    executions_total = int(
        (
            await session.execute(select(func.count()).select_from(Execution))
        ).scalar_one()
    )

    executions = list(
        (
            await session.execute(
                select(Execution).where(Execution.created_at >= cutoff)
            )
        )
        .scalars()
        .all()
    )

    counts = Counter(e.status for e in executions)
    completed = counts.get(str(ExecutionStatus.COMPLETED), 0)
    failed = counts.get(str(ExecutionStatus.FAILED), 0)
    cancelled = counts.get(str(ExecutionStatus.CANCELLED), 0)
    running = counts.get(str(ExecutionStatus.RUNNING), 0) + counts.get(
        str(ExecutionStatus.QUEUED), 0
    )

    # Success rate is measured over *finished* runs only. Counting in-flight
    # runs as failures would make the number drift with load.
    finished = completed + failed + cancelled
    success_rate = completed / finished if finished else None
    failure_rate = failed / finished if finished else None

    durations = sorted(
        e.duration_ms for e in executions if e.duration_ms is not None
    )
    avg_duration = sum(durations) / len(durations) if durations else None
    p95_duration = _percentile(durations, 0.95)

    failure_categories = Counter(
        e.error_category for e in executions if e.error_category
    )

    execution_ids = [e.id for e in executions]
    node_rows: list[NodeExecution] = []
    if execution_ids:
        node_rows = list(
            (
                await session.execute(
                    select(NodeExecution).where(
                        NodeExecution.execution_id.in_(execution_ids)
                    )
                )
            )
            .scalars()
            .all()
        )

    node_completed = sum(1 for r in node_rows if r.status == str(NodeStatus.COMPLETED))
    node_failed = sum(1 for r in node_rows if r.status == str(NodeStatus.FAILED))
    node_executed = node_completed + node_failed
    node_success_rate = node_completed / node_executed if node_executed else None

    total_attempts = sum(r.attempts for r in node_rows if r.attempts)
    nodes_retried = sum(1 for r in node_rows if (r.attempts or 0) > 1)
    # Retries beyond the first attempt, per executed node.
    retry_rate = (
        (total_attempts - node_executed) / node_executed if node_executed else None
    )

    workflow_by_execution = {e.id: e.workflow_id for e in executions}
    failures: dict[tuple[str, str], dict[str, Any]] = defaultdict(
        lambda: {"failures": 0, "last_error": None, "last_category": None}
    )
    for row in node_rows:
        if row.status != str(NodeStatus.FAILED):
            continue
        key = (workflow_by_execution.get(row.execution_id, ""), row.node_id)
        entry = failures[key]
        entry["failures"] += 1
        entry["node_type"] = row.node_type
        entry["name"] = row.name
        entry["last_error"] = row.error
        entry["last_category"] = row.error_category

    top_failures = [
        NodeFailureStat(
            node_id=node_id,
            node_type=entry.get("node_type", "unknown"),
            name=entry.get("name", node_id),
            workflow_id=workflow_id,
            failures=entry["failures"],
            last_error=entry["last_error"],
            last_category=entry["last_category"],
        )
        for (workflow_id, node_id), entry in sorted(
            failures.items(), key=lambda kv: -kv[1]["failures"]
        )[:10]
    ]

    by_day: dict[str, dict[str, int]] = {}
    for execution in executions:
        day = execution.created_at.date().isoformat()
        bucket = by_day.setdefault(
            day, {"date": day, "total": 0, "completed": 0, "failed": 0}
        )
        bucket["total"] += 1
        if execution.status == str(ExecutionStatus.COMPLETED):
            bucket["completed"] += 1
        elif execution.status == str(ExecutionStatus.FAILED):
            bucket["failed"] += 1

    recent = list(
        (
            await session.execute(
                select(Execution)
                .order_by(Execution.created_at.desc())
                .limit(recent_limit)
            )
        )
        .scalars()
        .all()
    )

    prompt_tokens = completion_tokens = llm_calls = 0
    all_reported: bool | None = None
    for row in node_rows:
        usage = row.token_usage or {}
        if not usage:
            continue
        llm_calls += 1
        prompt_tokens += int(usage.get("prompt_tokens", 0) or 0)
        completion_tokens += int(usage.get("completion_tokens", 0) or 0)
        reported = bool(usage.get("reported"))
        all_reported = reported if all_reported is None else (all_reported and reported)

    return DashboardMetrics(
        workflows_total=workflows_total,
        executions_total=executions_total,
        executions_window=len(executions),
        window_days=window_days,
        completed=completed,
        failed=failed,
        cancelled=cancelled,
        running=running,
        success_rate=success_rate,
        failure_rate=failure_rate,
        avg_duration_ms=avg_duration,
        p95_duration_ms=p95_duration,
        node_executions_total=len(node_rows),
        node_success_rate=node_success_rate,
        retry_rate=retry_rate,
        nodes_retried=nodes_retried,
        failure_categories=dict(failure_categories),
        top_node_failures=top_failures,
        executions_by_day=sorted(by_day.values(), key=lambda b: b["date"]),
        recent_executions=[ExecutionSummary.model_validate(e) for e in recent],
        llm_calls=llm_calls,
        token_usage={
            "prompt_tokens": prompt_tokens,
            "completion_tokens": completion_tokens,
            "total_tokens": prompt_tokens + completion_tokens,
        },
        token_usage_reported=all_reported,
    )


async def workflow_stats(session: AsyncSession, workflow_id: str) -> WorkflowStats:
    executions = list(
        (
            await session.execute(
                select(Execution)
                .where(Execution.workflow_id == workflow_id)
                .order_by(Execution.created_at.desc())
            )
        )
        .scalars()
        .all()
    )
    if not executions:
        return WorkflowStats(workflow_id=workflow_id)

    completed = sum(1 for e in executions if e.status == str(ExecutionStatus.COMPLETED))
    failed = sum(1 for e in executions if e.status == str(ExecutionStatus.FAILED))
    finished = completed + failed
    durations = [e.duration_ms for e in executions if e.duration_ms is not None]

    return WorkflowStats(
        workflow_id=workflow_id,
        executions=len(executions),
        completed=completed,
        failed=failed,
        success_rate=completed / finished if finished else None,
        avg_duration_ms=sum(durations) / len(durations) if durations else None,
        last_run_at=executions[0].created_at,
        last_status=ExecutionStatus(executions[0].status),
    )


def _percentile(sorted_values: list[int], fraction: float) -> float | None:
    """Nearest-rank percentile. Returns None for an empty sample."""
    if not sorted_values:
        return None
    if len(sorted_values) == 1:
        return float(sorted_values[0])
    rank = max(1, min(len(sorted_values), round(fraction * len(sorted_values))))
    return float(sorted_values[rank - 1])
