"""Workflow CRUD, validation and execution endpoints."""

from __future__ import annotations

import asyncio
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Query, status
from sqlalchemy.ext.asyncio import AsyncSession

from backend.db import get_session
from backend.engine.errors import WorkflowValidationError
from backend.schemas.execution import (
    ExecuteRequest,
    ExecutionRead,
    ExecutionSummary,
    WorkflowStats,
)
from backend.schemas.workflow import (
    ValidateRequest,
    ValidationResult,
    WorkflowCreate,
    WorkflowGraph,
    WorkflowRead,
    WorkflowSummary,
    WorkflowUpdate,
)
from backend.services import execution_service, metrics_service, workflow_service
from backend.services.workflow_service import WorkflowNotFound

router = APIRouter(prefix="/workflows", tags=["workflows"])


def _not_found(workflow_id: str) -> HTTPException:
    return HTTPException(
        status_code=status.HTTP_404_NOT_FOUND,
        detail=f"workflow '{workflow_id}' not found",
    )


def _invalid(exc: WorkflowValidationError) -> HTTPException:
    return HTTPException(
        status_code=422,
        detail={"message": exc.message, **exc.details},
    )


@router.get("", response_model=dict)
async def list_workflows(
    session: AsyncSession = Depends(get_session),
    limit: int = Query(50, ge=1, le=200),
    offset: int = Query(0, ge=0),
    search: str = Query("", max_length=200),
) -> dict[str, Any]:
    rows, total = await workflow_service.list_workflows(
        session, limit=limit, offset=offset, search=search
    )
    items = [
        WorkflowSummary(
            id=w.id,
            name=w.name,
            description=w.description,
            version=w.version,
            node_count=w.node_count,
            edge_count=w.edge_count,
            created_at=w.created_at,
            updated_at=w.updated_at,
        )
        for w in rows
    ]
    return {"items": items, "total": total, "limit": limit, "offset": offset}


@router.post("", response_model=WorkflowRead, status_code=status.HTTP_201_CREATED)
async def create_workflow(
    payload: WorkflowCreate, session: AsyncSession = Depends(get_session)
) -> WorkflowRead:
    try:
        workflow = await workflow_service.create_workflow(session, payload)
    except WorkflowValidationError as exc:
        raise _invalid(exc) from exc
    return WorkflowRead.model_validate(workflow)


@router.post("/validate", response_model=ValidationResult)
async def validate_graph_endpoint(payload: ValidateRequest) -> ValidationResult:
    """Validate a graph without saving it -- used by the editor as you type."""
    return workflow_service.validate_workflow_graph(payload.graph)


@router.get("/{workflow_id}", response_model=WorkflowRead)
async def get_workflow(
    workflow_id: str, session: AsyncSession = Depends(get_session)
) -> WorkflowRead:
    try:
        workflow = await workflow_service.get_workflow(session, workflow_id)
    except WorkflowNotFound as exc:
        raise _not_found(workflow_id) from exc
    return WorkflowRead.model_validate(workflow)


@router.put("/{workflow_id}", response_model=WorkflowRead)
async def update_workflow(
    workflow_id: str,
    payload: WorkflowUpdate,
    session: AsyncSession = Depends(get_session),
) -> WorkflowRead:
    try:
        workflow = await workflow_service.update_workflow(session, workflow_id, payload)
    except WorkflowNotFound as exc:
        raise _not_found(workflow_id) from exc
    except WorkflowValidationError as exc:
        raise _invalid(exc) from exc
    return WorkflowRead.model_validate(workflow)


@router.delete("/{workflow_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_workflow(
    workflow_id: str, session: AsyncSession = Depends(get_session)
) -> None:
    try:
        await workflow_service.delete_workflow(session, workflow_id)
    except WorkflowNotFound as exc:
        raise _not_found(workflow_id) from exc


@router.get("/{workflow_id}/validate", response_model=ValidationResult)
async def validate_saved_workflow(
    workflow_id: str, session: AsyncSession = Depends(get_session)
) -> ValidationResult:
    try:
        workflow = await workflow_service.get_workflow(session, workflow_id)
    except WorkflowNotFound as exc:
        raise _not_found(workflow_id) from exc
    graph = WorkflowGraph.model_validate(workflow.graph)
    return workflow_service.validate_workflow_graph(graph)


@router.post("/{workflow_id}/execute", response_model=ExecutionRead)
async def execute_workflow(
    workflow_id: str,
    payload: ExecuteRequest,
    session: AsyncSession = Depends(get_session),
) -> ExecutionRead:
    """Run a workflow.

    ``wait=true`` (the default) runs it inline and returns the finished
    execution.  ``wait=false`` returns immediately with a QUEUED execution
    that runs as a background task and can be polled or cancelled.
    """
    try:
        workflow = await workflow_service.get_workflow(session, workflow_id)
    except WorkflowNotFound as exc:
        raise _not_found(workflow_id) from exc

    graph = WorkflowGraph.model_validate(workflow.graph)
    validation = workflow_service.validate_workflow_graph(graph)
    if not validation.valid:
        raise HTTPException(
            status_code=422,
            detail={
                "message": "workflow is not valid and cannot be executed",
                "issues": [i.model_dump() for i in validation.errors],
            },
        )

    execution = await execution_service.create_execution(
        session, workflow, payload.input
    )
    graph_document = dict(workflow.graph)

    if payload.wait:
        await execution_service.run_execution(execution.id, graph_document)
    else:
        # Fire-and-forget within this worker; the client polls the execution.
        task = asyncio.create_task(
            execution_service.run_execution(execution.id, graph_document),
            name=f"execute:{execution.id}",
        )
        _BACKGROUND_TASKS.add(task)
        task.add_done_callback(_BACKGROUND_TASKS.discard)

    refreshed = await execution_service.get_execution(session, execution.id)
    return ExecutionRead.model_validate(refreshed)


@router.get("/{workflow_id}/executions", response_model=list[ExecutionSummary])
async def workflow_executions(
    workflow_id: str,
    session: AsyncSession = Depends(get_session),
    limit: int = Query(25, ge=1, le=200),
    offset: int = Query(0, ge=0),
) -> list[ExecutionSummary]:
    rows = await execution_service.list_executions(
        session, workflow_id=workflow_id, limit=limit, offset=offset
    )
    return [ExecutionSummary.model_validate(r) for r in rows]


@router.get("/{workflow_id}/stats", response_model=WorkflowStats)
async def workflow_statistics(
    workflow_id: str, session: AsyncSession = Depends(get_session)
) -> WorkflowStats:
    try:
        await workflow_service.get_workflow(session, workflow_id)
    except WorkflowNotFound as exc:
        raise _not_found(workflow_id) from exc
    return await metrics_service.workflow_stats(session, workflow_id)


#: Strong references to background tasks; without this the event loop may
#: garbage-collect a running task mid-execution.
_BACKGROUND_TASKS: set[asyncio.Task] = set()
