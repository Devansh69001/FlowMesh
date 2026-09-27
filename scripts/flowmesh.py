"""Command-line tool for validating and running workflow documents.

No database and no server required -- it drives the engine directly, which
makes it useful in CI and for quick checks while authoring a graph.

    python -m scripts.flowmesh validate workflows/lead_enrichment.json
    python -m scripts.flowmesh run workflows/lead_enrichment.json
    python -m scripts.flowmesh run workflows/lead_enrichment.json --input '{"handle":"octocat"}'
    python -m scripts.flowmesh list-nodes
"""

from __future__ import annotations

import argparse
import asyncio
import json
import sys
from pathlib import Path
from typing import Any

from backend.engine.executor import WorkflowExecutor
from backend.engine.graph import validate_graph
from backend.enums import ExecutionStatus
from backend.nodes import list_specs
from backend.schemas.workflow import WorkflowGraph


def load_document(path: str) -> dict[str, Any]:
    file_path = Path(path)
    if not file_path.exists():
        raise SystemExit(f"no such file: {path}")
    document = json.loads(file_path.read_text(encoding="utf-8"))
    # Accept both a bare graph and the {name, description, graph} wrapper.
    return document if "graph" in document else {"name": file_path.stem, "graph": document}


def cmd_validate(args: argparse.Namespace) -> int:
    document = load_document(args.path)
    graph = WorkflowGraph.model_validate(document["graph"])
    result = validate_graph(graph)

    print(f"{document.get('name', args.path)}")
    print(f"  nodes: {result.node_count}  edges: {result.edge_count}")
    if result.execution_layers:
        print("  execution layers:")
        for index, layer in enumerate(result.execution_layers):
            print(f"    {index + 1}. {', '.join(layer)}")

    for issue in result.issues:
        marker = "ERROR " if issue.severity == "error" else "WARN  "
        location = f" [{issue.node_id}]" if issue.node_id else ""
        print(f"  {marker}{issue.code}{location}: {issue.message}")

    print(f"  => {'VALID' if result.valid else 'INVALID'}")
    return 0 if result.valid else 1


def cmd_run(args: argparse.Namespace) -> int:
    document = load_document(args.path)
    graph = WorkflowGraph.model_validate(document["graph"])

    if args.input:
        trigger: Any = json.loads(args.input)
    else:
        trigger = document.get("input") or _sample_input(graph)

    outcome = asyncio.run(
        WorkflowExecutor(graph, execution_id=f"cli-{Path(args.path).stem}").run(trigger)
    )

    print(f"status   : {outcome.status}")
    print(f"duration : {outcome.duration_ms} ms")
    if outcome.error:
        print(f"error    : [{outcome.error_category}] {outcome.error}")
        if outcome.failed_node_id:
            print(f"failed at: {outcome.failed_node_id}")

    print("\nnode                 status      tries  duration")
    print("-" * 56)
    for record in outcome.node_records:
        print(
            f"{record['node_id'][:20]:<20} {record['status']:<11} "
            f"{record['attempts']:>5}  {record['duration_ms']} ms"
        )

    if args.verbose:
        print("\noutput:")
        print(json.dumps(outcome.output, indent=2, default=str))
        print("\nmetrics:")
        print(json.dumps(outcome.metrics, indent=2, default=str))
    else:
        print("\noutput:")
        print(json.dumps(outcome.output, indent=2, default=str)[:1200])

    return 0 if outcome.status is ExecutionStatus.COMPLETED else 1


def cmd_list_nodes(_: argparse.Namespace) -> int:
    for spec in list_specs():
        print(f"{spec.type:<16} {spec.category:<12} {spec.description}")
    return 0


def _sample_input(graph: WorkflowGraph) -> dict:
    for node in graph.nodes:
        if str(node.type) == "input":
            sample = node.config.get("sample_input")
            if isinstance(sample, dict):
                return sample
    return {}


def main() -> int:
    parser = argparse.ArgumentParser(prog="flowmesh", description=__doc__)
    subparsers = parser.add_subparsers(dest="command", required=True)

    validate_parser = subparsers.add_parser("validate", help="validate a workflow file")
    validate_parser.add_argument("path")
    validate_parser.set_defaults(func=cmd_validate)

    run_parser = subparsers.add_parser("run", help="execute a workflow file")
    run_parser.add_argument("path")
    run_parser.add_argument("--input", help="JSON trigger payload")
    run_parser.add_argument("-v", "--verbose", action="store_true")
    run_parser.set_defaults(func=cmd_run)

    nodes_parser = subparsers.add_parser("list-nodes", help="list supported node types")
    nodes_parser.set_defaults(func=cmd_list_nodes)

    args = parser.parse_args()
    return args.func(args)


if __name__ == "__main__":
    sys.exit(main())
