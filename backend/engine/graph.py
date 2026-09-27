"""Graph analysis: validation, cycle detection and dependency ordering.

The analyzer is deliberately pure -- it takes a :class:`WorkflowGraph` and
returns findings.  It never touches the database, the network or the clock,
which makes it trivially testable and lets the API validate a graph the user
is still editing.
"""

from __future__ import annotations

from collections import defaultdict, deque

from backend.enums import NodeType, ValidationSeverity
from backend.schemas.workflow import (
    CONDITION_HANDLES,
    EdgeDefinition,
    NodeDefinition,
    ValidationIssue,
    ValidationResult,
    WorkflowGraph,
)


class WorkflowGraphAnalyzer:
    """Static analysis of a workflow document."""

    def __init__(self, graph: WorkflowGraph) -> None:
        self.graph = graph
        self.nodes: dict[str, NodeDefinition] = {}
        self.outgoing: dict[str, list[EdgeDefinition]] = defaultdict(list)
        self.incoming: dict[str, list[EdgeDefinition]] = defaultdict(list)
        self._index()

    # -- indexing ---------------------------------------------------------
    def _index(self) -> None:
        for node in self.graph.nodes:
            # Duplicates are reported by validate(); keep the first.
            self.nodes.setdefault(node.id, node)
        for edge in self.graph.edges:
            if edge.source in self.nodes and edge.target in self.nodes:
                self.outgoing[edge.source].append(edge)
                self.incoming[edge.target].append(edge)

    # -- public API -------------------------------------------------------
    def validate(self) -> ValidationResult:
        issues: list[ValidationIssue] = []
        issues += self._check_nodes()
        issues += self._check_edges()

        structural_error = any(
            i.severity == ValidationSeverity.ERROR for i in issues
        )

        cycles = self.find_cycles()
        if cycles and not self.graph.settings.allow_cycles:
            for cycle in cycles:
                issues.append(
                    ValidationIssue(
                        severity=ValidationSeverity.ERROR,
                        code="cycle_detected",
                        message=(
                            "the graph contains a cycle, which this engine does "
                            "not support: " + " -> ".join(cycle)
                        ),
                        node_id=cycle[0],
                    )
                )
        elif cycles and self.graph.settings.allow_cycles:
            issues.append(
                ValidationIssue(
                    severity=ValidationSeverity.ERROR,
                    code="cycles_unsupported",
                    message=(
                        "settings.allow_cycles is set but cyclic execution is not "
                        "implemented; remove the cycle"
                    ),
                )
            )

        issues += self._check_semantics()
        issues += self._check_references()

        layers: list[list[str]] = []
        if not cycles and not structural_error:
            layers = self.execution_layers()
            issues += self._check_reachability(layers)

        valid = not any(i.severity == ValidationSeverity.ERROR for i in issues)
        return ValidationResult(
            valid=valid,
            issues=issues,
            execution_layers=layers,
            node_count=len(self.graph.nodes),
            edge_count=len(self.graph.edges),
        )

    # -- structural checks ------------------------------------------------
    def _check_nodes(self) -> list[ValidationIssue]:
        issues: list[ValidationIssue] = []
        if not self.graph.nodes:
            issues.append(
                ValidationIssue(
                    severity=ValidationSeverity.ERROR,
                    code="empty_graph",
                    message="a workflow needs at least one node",
                )
            )
            return issues

        seen: set[str] = set()
        for node in self.graph.nodes:
            if node.id in seen:
                issues.append(
                    ValidationIssue(
                        severity=ValidationSeverity.ERROR,
                        code="duplicate_node_id",
                        message=f"node id '{node.id}' is used more than once",
                        node_id=node.id,
                    )
                )
            seen.add(node.id)
            issues += self._check_node_config(node)
        return issues

    def _check_node_config(self, node: NodeDefinition) -> list[ValidationIssue]:
        from backend.nodes import get_handler  # local import avoids a cycle

        handler = get_handler(node.type)
        if handler is None:
            return [
                ValidationIssue(
                    severity=ValidationSeverity.ERROR,
                    code="unsupported_node_type",
                    message=f"node type '{node.type}' is not supported",
                    node_id=node.id,
                )
            ]
        return [
            ValidationIssue(
                severity=problem.get("severity", ValidationSeverity.ERROR),
                code=problem["code"],
                message=problem["message"],
                node_id=node.id,
                path=problem.get("path"),
            )
            for problem in handler.validate_config(node)
        ]

    def _check_edges(self) -> list[ValidationIssue]:
        issues: list[ValidationIssue] = []
        seen_ids: set[str] = set()
        seen_pairs: set[tuple[str, str, str]] = set()

        for edge in self.graph.edges:
            if edge.id in seen_ids:
                issues.append(
                    ValidationIssue(
                        severity=ValidationSeverity.ERROR,
                        code="duplicate_edge_id",
                        message=f"edge id '{edge.id}' is used more than once",
                        edge_id=edge.id,
                    )
                )
            seen_ids.add(edge.id)

            if edge.source not in self.nodes:
                issues.append(
                    ValidationIssue(
                        severity=ValidationSeverity.ERROR,
                        code="dangling_edge_source",
                        message=(
                            f"edge '{edge.id}' references unknown source node "
                            f"'{edge.source}'"
                        ),
                        edge_id=edge.id,
                    )
                )
            if edge.target not in self.nodes:
                issues.append(
                    ValidationIssue(
                        severity=ValidationSeverity.ERROR,
                        code="dangling_edge_target",
                        message=(
                            f"edge '{edge.id}' references unknown target node "
                            f"'{edge.target}'"
                        ),
                        edge_id=edge.id,
                    )
                )
            if edge.source == edge.target:
                issues.append(
                    ValidationIssue(
                        severity=ValidationSeverity.ERROR,
                        code="self_loop",
                        message=f"node '{edge.source}' cannot connect to itself",
                        edge_id=edge.id,
                        node_id=edge.source,
                    )
                )

            key = (edge.source, edge.source_handle, edge.target)
            if key in seen_pairs:
                issues.append(
                    ValidationIssue(
                        severity=ValidationSeverity.WARNING,
                        code="duplicate_edge",
                        message=(
                            f"'{edge.source}' is connected to '{edge.target}' more "
                            "than once on the same handle"
                        ),
                        edge_id=edge.id,
                    )
                )
            seen_pairs.add(key)

            source = self.nodes.get(edge.source)
            if source is not None:
                issues += self._check_handle(edge, source)
        return issues

    def _check_handle(
        self, edge: EdgeDefinition, source: NodeDefinition
    ) -> list[ValidationIssue]:
        if source.type == NodeType.CONDITION:
            if edge.source_handle not in CONDITION_HANDLES:
                return [
                    ValidationIssue(
                        severity=ValidationSeverity.ERROR,
                        code="invalid_condition_handle",
                        message=(
                            f"edge '{edge.id}' leaves condition '{source.id}' on "
                            f"handle '{edge.source_handle}'; expected one of "
                            f"{list(CONDITION_HANDLES)}"
                        ),
                        edge_id=edge.id,
                        node_id=source.id,
                    )
                ]
        elif edge.source_handle != "default":
            return [
                ValidationIssue(
                    severity=ValidationSeverity.ERROR,
                    code="invalid_source_handle",
                    message=(
                        f"node '{source.id}' of type '{source.type}' only emits on "
                        f"the 'default' handle, not '{edge.source_handle}'"
                    ),
                    edge_id=edge.id,
                    node_id=source.id,
                )
            ]
        return []

    # -- semantic checks --------------------------------------------------
    def _check_semantics(self) -> list[ValidationIssue]:
        issues: list[ValidationIssue] = []
        types = [n.type for n in self.graph.nodes]

        if NodeType.INPUT not in types:
            issues.append(
                ValidationIssue(
                    severity=ValidationSeverity.ERROR,
                    code="missing_input_node",
                    message="a workflow needs exactly one input node to trigger it",
                )
            )
        elif types.count(NodeType.INPUT) > 1:
            issues.append(
                ValidationIssue(
                    severity=ValidationSeverity.ERROR,
                    code="multiple_input_nodes",
                    message=(
                        "a workflow must have exactly one input node "
                        f"(found {types.count(NodeType.INPUT)})"
                    ),
                )
            )

        if NodeType.OUTPUT not in types:
            issues.append(
                ValidationIssue(
                    severity=ValidationSeverity.WARNING,
                    code="missing_output_node",
                    message=(
                        "the workflow has no output node, so the run will produce "
                        "no result payload"
                    ),
                )
            )

        for node in self.graph.nodes:
            if node.type == NodeType.INPUT and self.incoming[node.id]:
                issues.append(
                    ValidationIssue(
                        severity=ValidationSeverity.ERROR,
                        code="input_has_incoming_edge",
                        message=f"input node '{node.id}' cannot have incoming edges",
                        node_id=node.id,
                    )
                )
            if node.type == NodeType.OUTPUT and self.outgoing[node.id]:
                issues.append(
                    ValidationIssue(
                        severity=ValidationSeverity.ERROR,
                        code="output_has_outgoing_edge",
                        message=f"output node '{node.id}' cannot have outgoing edges",
                        node_id=node.id,
                    )
                )
            if (
                node.type == NodeType.CONDITION
                and len(self.outgoing[node.id]) > 0
            ):
                handles = {e.source_handle for e in self.outgoing[node.id]}
                missing = set(CONDITION_HANDLES) - handles
                if missing:
                    issues.append(
                        ValidationIssue(
                            severity=ValidationSeverity.WARNING,
                            code="condition_branch_unconnected",
                            message=(
                                f"condition '{node.id}' has nothing connected to its "
                                f"{sorted(missing)} branch; that path ends the run"
                            ),
                            node_id=node.id,
                        )
                    )
            if (
                node.type != NodeType.INPUT
                and not self.incoming[node.id]
                and len(self.graph.nodes) > 1
            ):
                issues.append(
                    ValidationIssue(
                        severity=ValidationSeverity.WARNING,
                        code="orphan_node",
                        message=(
                            f"node '{node.id}' has no incoming edges and will never "
                            "receive data"
                        ),
                        node_id=node.id,
                    )
                )
        return issues

    def _check_references(self) -> list[ValidationIssue]:
        """A node may only reference nodes that are genuinely upstream of it."""
        from backend.nodes import get_handler

        issues: list[ValidationIssue] = []
        ancestors = self.ancestors()
        for node in self.graph.nodes:
            handler = get_handler(node.type)
            if handler is None:
                continue
            for referenced in sorted(handler.referenced_nodes(node)):
                if referenced not in self.nodes:
                    issues.append(
                        ValidationIssue(
                            severity=ValidationSeverity.ERROR,
                            code="unknown_reference",
                            message=(
                                f"node '{node.id}' references '{referenced}', which "
                                "is not a node in this workflow"
                            ),
                            node_id=node.id,
                        )
                    )
                elif referenced not in ancestors.get(node.id, set()):
                    issues.append(
                        ValidationIssue(
                            severity=ValidationSeverity.ERROR,
                            code="reference_not_upstream",
                            message=(
                                f"node '{node.id}' references '{referenced}', but "
                                "there is no path from it to this node, so its "
                                "output will not be available"
                            ),
                            node_id=node.id,
                        )
                    )
        return issues

    def _check_reachability(self, layers: list[list[str]]) -> list[ValidationIssue]:
        ordered = {node_id for layer in layers for node_id in layer}
        roots = [n.id for n in self.graph.nodes if n.type == NodeType.INPUT]
        reachable = self.reachable_from(roots)
        return [
            ValidationIssue(
                severity=ValidationSeverity.WARNING,
                code="unreachable_node",
                message=(
                    f"node '{node_id}' is not reachable from the input node and "
                    "will never execute"
                ),
                node_id=node_id,
            )
            for node_id in sorted(ordered - reachable)
        ]

    # -- graph algorithms -------------------------------------------------
    def find_cycles(self) -> list[list[str]]:
        """Return every elementary cycle found by an iterative DFS.

        Iterative rather than recursive so a 200-node adversarial graph cannot
        blow the Python stack.
        """
        WHITE, GREY, BLACK = 0, 1, 2
        colour = dict.fromkeys(self.nodes, WHITE)
        cycles: list[list[str]] = []
        seen_signatures: set[frozenset[str]] = set()

        for start in self.nodes:
            if colour[start] != WHITE:
                continue
            stack: list[tuple[str, int]] = [(start, 0)]
            path: list[str] = []
            colour[start] = GREY
            path.append(start)
            while stack:
                node_id, edge_index = stack[-1]
                edges = self.outgoing[node_id]
                if edge_index < len(edges):
                    stack[-1] = (node_id, edge_index + 1)
                    nxt = edges[edge_index].target
                    if colour.get(nxt) == GREY:
                        cycle = [*path[path.index(nxt) :], nxt]
                        signature = frozenset(cycle)
                        if signature not in seen_signatures:
                            seen_signatures.add(signature)
                            cycles.append(cycle)
                    elif colour.get(nxt) == WHITE:
                        colour[nxt] = GREY
                        path.append(nxt)
                        stack.append((nxt, 0))
                else:
                    colour[node_id] = BLACK
                    stack.pop()
                    if path:
                        path.pop()
        return cycles

    def execution_layers(self) -> list[list[str]]:
        """Kahn's algorithm, grouped into parallel-safe layers."""
        indegree = {node_id: len(self.incoming[node_id]) for node_id in self.nodes}
        ready = deque(sorted(n for n, d in indegree.items() if d == 0))
        layers: list[list[str]] = []

        while ready:
            layer = sorted(ready)
            layers.append(layer)
            ready = deque()
            for node_id in layer:
                for edge in self.outgoing[node_id]:
                    indegree[edge.target] -= 1
                    if indegree[edge.target] == 0:
                        ready.append(edge.target)
        return layers

    def topological_order(self) -> list[str]:
        return [node_id for layer in self.execution_layers() for node_id in layer]

    def reachable_from(self, roots: list[str]) -> set[str]:
        seen: set[str] = set()
        queue = deque(r for r in roots if r in self.nodes)
        seen.update(queue)
        while queue:
            node_id = queue.popleft()
            for edge in self.outgoing[node_id]:
                if edge.target not in seen:
                    seen.add(edge.target)
                    queue.append(edge.target)
        return seen

    def ancestors(self) -> dict[str, set[str]]:
        """Transitive predecessors of every node (empty for cyclic graphs)."""
        result: dict[str, set[str]] = {node_id: set() for node_id in self.nodes}
        for node_id in self.topological_order():
            acc: set[str] = set()
            for edge in self.incoming[node_id]:
                acc.add(edge.source)
                acc |= result.get(edge.source, set())
            result[node_id] = acc
        return result

    def entry_nodes(self) -> list[str]:
        return [n.id for n in self.graph.nodes if not self.incoming[n.id]]

    def terminal_nodes(self) -> list[str]:
        return [n.id for n in self.graph.nodes if not self.outgoing[n.id]]


def validate_graph(graph: WorkflowGraph) -> ValidationResult:
    """Convenience wrapper used by the API and the CLI."""
    return WorkflowGraphAnalyzer(graph).validate()
