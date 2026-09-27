"""Execution history, live status and cancellation."""

from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Query, status
from sqlalchemy.ext.asyncio import AsyncSession

from backend.db import get_session
from backend.enums import ExecutionStatus
from backend.schemas.execution import (
    DashboardMetrics,
    ExecutionRead,
    ExecutionSummary,
    NodeExecutionRead,
)
from backend.services import execution_service, metrics_service
from backend.services.execution_service import ExecutionNotFound

router = APIRouter(tags=["executions"])


@router.get("/executions", response_model=list[ExecutionSummary])
async def list_executions(
    session: AsyncSession = Depends(get_session),
    workflow_id: str | None = Query(None),
    execution_status: ExecutionStatus | None = Query(None, alias="status"),
    limit: int = Query(50, ge=1, le=200),
    offset: int = Query(0, ge=0),
    since_days: int | None = Query(None, ge=1, le=365),
) -> list[ExecutionSummary]:
    rows = await execution_service.list_executions(
        session,
        workflow_id=workflow_id,
        status=execution_status,
        limit=limit,
        offset=offset,
        since_days=since_days,
    )
    return [ExecutionSummary.model_validate(r) for r in rows]


@router.get("/executions/{execution_id}", response_model=ExecutionRead)
async def get_execution(
    execution_id: str, session: AsyncSession = Depends(get_session)
) -> ExecutionRead:
    try:
        execution = await execution_service.get_execution(session, execution_id)
    except ExecutionNotFound as exc:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"execution '{execution_id}' not found",
        ) from exc
    return ExecutionRead.model_validate(execution)


@router.get(
    "/executions/{execution_id}/log", response_model=list[NodeExecutionRead]
)
async def execution_log(
    execution_id: str, session: AsyncSession = Depends(get_session)
) -> list[NodeExecutionRead]:
    """The per-node execution log: status, timing, output summary, error.

    Outputs are truncated and secret values are redacted before they are
    persisted, so nothing sensitive can be read back through this endpoint.
    """
    try:
        execution = await execution_service.get_execution(session, execution_id)
    except ExecutionNotFound as exc:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"execution '{execution_id}' not found",
        ) from exc
    return [
        NodeExecutionRead.model_validate(row) for row in execution.node_executions
    ]


@router.post("/executions/{execution_id}/cancel", response_model=ExecutionRead)
async def cancel_execution(
    execution_id: str, session: AsyncSession = Depends(get_session)
) -> ExecutionRead:
    try:
        await execution_service.cancel_execution(session, execution_id)
        execution = await execution_service.get_execution(session, execution_id)
    except ExecutionNotFound as exc:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"execution '{execution_id}' not found",
        ) from exc
    return ExecutionRead.model_validate(execution)


@router.get("/metrics/dashboard", response_model=DashboardMetrics, tags=["metrics"])
async def dashboard(
    session: AsyncSession = Depends(get_session),
    window_days: int = Query(30, ge=1, le=365),
) -> DashboardMetrics:
    return await metrics_service.dashboard_metrics(session, window_days=window_days)
