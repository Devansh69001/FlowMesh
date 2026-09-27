"""Workflow CRUD.

A workflow is only written after its graph validates, so the database never
holds a document the engine would refuse to run.  Warnings do not block a
save -- an in-progress graph with an unconnected branch is a normal thing to
want to keep.
"""

from __future__ import annotations

from typing import Any

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from backend.engine.errors import WorkflowValidationError
from backend.engine.graph import validate_graph
from backend.models import Workflow
from backend.schemas.workflow import (
    ValidationResult,
    WorkflowCreate,
    WorkflowGraph,
    WorkflowUpdate,
)


class WorkflowNotFound(Exception):
    def __init__(self, workflow_id: str) -> None:
        super().__init__(f"workflow '{workflow_id}' not found")
        self.workflow_id = workflow_id


async def create_workflow(session: AsyncSession, payload: WorkflowCreate) -> Workflow:
    result = validate_graph(payload.graph)
    if not result.valid:
        raise WorkflowValidationError(
            "workflow graph is invalid",
            details={"issues": [i.model_dump() for i in result.issues]},
        )

    workflow = Workflow(
        name=payload.name.strip(),
        description=payload.description.strip(),
        graph=payload.graph.model_dump(mode="json"),
        version=1,
    )
    session.add(workflow)
    await session.commit()
    await session.refresh(workflow)
    return workflow


async def get_workflow(session: AsyncSession, workflow_id: str) -> Workflow:
    workflow = await session.get(Workflow, workflow_id)
    if workflow is None:
        raise WorkflowNotFound(workflow_id)
    return workflow


async def list_workflows(
    session: AsyncSession, *, limit: int = 100, offset: int = 0, search: str = ""
) -> tuple[list[Workflow], int]:
    statement = select(Workflow)
    count_statement = select(func.count()).select_from(Workflow)

    if search.strip():
        pattern = f"%{search.strip()}%"
        statement = statement.where(Workflow.name.ilike(pattern))
        count_statement = count_statement.where(Workflow.name.ilike(pattern))

    statement = (
        statement.order_by(Workflow.updated_at.desc()).limit(limit).offset(offset)
    )
    rows = (await session.execute(statement)).scalars().all()
    total = (await session.execute(count_statement)).scalar_one()
    return list(rows), int(total)


async def update_workflow(
    session: AsyncSession, workflow_id: str, payload: WorkflowUpdate
) -> Workflow:
    workflow = await get_workflow(session, workflow_id)

    if payload.name is not None:
        workflow.name = payload.name.strip()
    if payload.description is not None:
        workflow.description = payload.description.strip()

    if payload.graph is not None:
        result = validate_graph(payload.graph)
        if not result.valid:
            raise WorkflowValidationError(
                "workflow graph is invalid",
                details={"issues": [i.model_dump() for i in result.issues]},
            )
        new_graph = payload.graph.model_dump(mode="json")
        # Only bump the version when the graph actually changed; renaming a
        # workflow should not invalidate the history of which revision ran.
        if new_graph != workflow.graph:
            workflow.graph = new_graph
            workflow.version += 1

    await session.commit()
    await session.refresh(workflow)
    return workflow


async def delete_workflow(session: AsyncSession, workflow_id: str) -> None:
    workflow = await get_workflow(session, workflow_id)
    # Executions cascade: keeping orphaned run history would be misleading.
    await session.delete(workflow)
    await session.commit()


def validate_workflow_graph(graph: WorkflowGraph) -> ValidationResult:
    return validate_graph(graph)


def parse_graph(raw: dict[str, Any]) -> WorkflowGraph:
    """Validate a raw JSON document into a typed graph."""
    return WorkflowGraph.model_validate(raw)
