"""Load the example workflows in ``workflows/*.json`` into the database.

Idempotent: a workflow with the same name is updated rather than duplicated,
so this is safe to run on every container start.

    python -m scripts.seed_examples            # load / update the examples
    python -m scripts.seed_examples --run      # also execute each one once
"""

from __future__ import annotations

import argparse
import asyncio
import json
import sys
from pathlib import Path

from backend.db import dispose_db, init_db, session_scope
from backend.engine.graph import validate_graph
from backend.schemas.workflow import WorkflowCreate, WorkflowGraph, WorkflowUpdate
from backend.services import execution_service, workflow_service

ROOT = Path(__file__).resolve().parent.parent
WORKFLOW_DIR = ROOT / "workflows"


async def seed(run_after: bool = False) -> int:
    await init_db()
    failures = 0

    try:
        for path in sorted(WORKFLOW_DIR.glob("*.json")):
            document = json.loads(path.read_text(encoding="utf-8"))
            name = document.get("name", path.stem)
            graph = WorkflowGraph.model_validate(document["graph"])

            result = validate_graph(graph)
            if not result.valid:
                print(f"[SKIP] {name}: graph is invalid")
                for issue in result.errors:
                    print(f"       - {issue.code}: {issue.message}")
                failures += 1
                continue

            async with session_scope() as session:
                existing, _ = await workflow_service.list_workflows(
                    session, search=name, limit=1
                )
                match = next((w for w in existing if w.name == name), None)

                if match:
                    workflow = await workflow_service.update_workflow(
                        session,
                        match.id,
                        WorkflowUpdate(
                            name=name,
                            description=document.get("description", ""),
                            graph=graph,
                        ),
                    )
                    action = "updated"
                else:
                    workflow = await workflow_service.create_workflow(
                        session,
                        WorkflowCreate(
                            name=name,
                            description=document.get("description", ""),
                            graph=graph,
                        ),
                    )
                    action = "created"

                workflow_id = workflow.id
                graph_document = dict(workflow.graph)

            warnings = len(result.warnings)
            print(
                f"[OK]   {name}: {action} (id={workflow_id}, "
                f"{result.node_count} nodes, {result.edge_count} edges"
                + (f", {warnings} warning(s)" if warnings else "")
                + ")"
            )

            if run_after:
                sample = _sample_input(graph)
                async with session_scope() as session:
                    workflow = await workflow_service.get_workflow(session, workflow_id)
                    execution = await execution_service.create_execution(
                        session, workflow, sample
                    )
                    execution_id = execution.id

                outcome = await execution_service.run_execution(
                    execution_id, graph_document
                )
                marker = "OK" if str(outcome.status) == "COMPLETED" else "FAIL"
                print(
                    f"       run -> {outcome.status} in {outcome.duration_ms} ms [{marker}]"
                )
                if outcome.error:
                    print(f"       error: {outcome.error}")
                if str(outcome.status) != "COMPLETED":
                    failures += 1
    finally:
        await dispose_db()

    return failures


def _sample_input(graph: WorkflowGraph) -> dict:
    for node in graph.nodes:
        if str(node.type) == "input":
            sample = node.config.get("sample_input")
            if isinstance(sample, dict):
                return sample
    return {}


def main() -> int:
    parser = argparse.ArgumentParser(description="Seed the example workflows.")
    parser.add_argument(
        "--run",
        action="store_true",
        help="execute each workflow once after seeding it",
    )
    args = parser.parse_args()
    failures = asyncio.run(seed(run_after=args.run))
    if failures:
        print(f"\n{failures} workflow(s) did not seed or run cleanly.")
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
