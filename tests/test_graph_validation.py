"""Graph validation, cycle detection and dependency ordering."""

from __future__ import annotations

import pytest
from pydantic import ValidationError

from backend.engine.graph import WorkflowGraphAnalyzer, validate_graph
from backend.schemas.workflow import NodeDefinition, WorkflowGraph
from tests.conftest import linear_graph, make_graph


def codes(result) -> set[str]:
    return {issue.code for issue in result.errors}


def warning_codes(result) -> set[str]:
    return {issue.code for issue in result.warnings}


class TestStructure:
    def test_valid_linear_graph_passes(self):
        result = validate_graph(linear_graph())
        assert result.valid
        assert result.node_count == 3
        assert result.edge_count == 2

    def test_empty_graph_is_rejected(self):
        result = validate_graph(WorkflowGraph())
        assert not result.valid
        assert "empty_graph" in codes(result)

    def test_duplicate_node_id_is_rejected(self):
        graph = make_graph(
            [
                {"id": "a", "type": "input"},
                {"id": "a", "type": "output"},
            ],
            [],
        )
        assert "duplicate_node_id" in codes(validate_graph(graph))

    def test_dangling_edge_endpoints_are_rejected(self):
        graph = make_graph(
            [{"id": "a", "type": "input"}, {"id": "b", "type": "output"}],
            [
                {"id": "e1", "source": "a", "target": "ghost"},
                {"id": "e2", "source": "phantom", "target": "b"},
            ],
        )
        found = codes(validate_graph(graph))
        assert "dangling_edge_target" in found
        assert "dangling_edge_source" in found

    def test_self_loop_is_rejected(self):
        graph = make_graph(
            [
                {"id": "a", "type": "input"},
                {"id": "b", "type": "json_transform", "config": {"mapping": {"x": 1}}},
                {"id": "c", "type": "output"},
            ],
            [
                {"id": "e1", "source": "a", "target": "b"},
                {"id": "e2", "source": "b", "target": "b"},
                {"id": "e3", "source": "b", "target": "c"},
            ],
        )
        assert "self_loop" in codes(validate_graph(graph))

    def test_invalid_node_id_is_rejected_by_the_schema(self):
        with pytest.raises(ValidationError):
            NodeDefinition(id="9-starts-with-digit", type="input")
        with pytest.raises(ValidationError):
            NodeDefinition(id="has spaces", type="input")
        with pytest.raises(ValidationError):
            NodeDefinition(id="", type="input")

    def test_unsupported_node_type_is_rejected_by_the_schema(self):
        with pytest.raises(ValidationError):
            NodeDefinition(id="a", type="shell_exec")

    def test_input_node_is_required_and_unique(self):
        no_input = make_graph(
            [{"id": "a", "type": "output"}],
            [],
        )
        assert "missing_input_node" in codes(validate_graph(no_input))

        two_inputs = make_graph(
            [
                {"id": "a", "type": "input"},
                {"id": "b", "type": "input"},
                {"id": "c", "type": "output"},
            ],
            [
                {"id": "e1", "source": "a", "target": "c"},
                {"id": "e2", "source": "b", "target": "c"},
            ],
        )
        assert "multiple_input_nodes" in codes(validate_graph(two_inputs))

    def test_terminal_node_rules(self):
        graph = make_graph(
            [
                {"id": "a", "type": "input"},
                {"id": "b", "type": "output"},
                {"id": "c", "type": "output"},
            ],
            [
                {"id": "e1", "source": "a", "target": "b"},
                {"id": "e2", "source": "b", "target": "c"},
            ],
        )
        assert "output_has_outgoing_edge" in codes(validate_graph(graph))

    def test_condition_handles_are_enforced(self):
        graph = make_graph(
            [
                {"id": "a", "type": "input"},
                {
                    "id": "gate",
                    "type": "condition",
                    "config": {
                        "mode": "rules",
                        "rules": [{"left": 1, "operator": "eq", "right": 1}],
                    },
                },
                {"id": "out", "type": "output"},
            ],
            [
                {"id": "e1", "source": "a", "target": "gate"},
                {"id": "e2", "source": "gate", "target": "out", "source_handle": "maybe"},
            ],
        )
        assert "invalid_condition_handle" in codes(validate_graph(graph))

    def test_non_condition_node_cannot_use_branch_handles(self):
        graph = make_graph(
            [
                {"id": "a", "type": "input"},
                {"id": "out", "type": "output"},
            ],
            [{"id": "e1", "source": "a", "target": "out", "source_handle": "true"}],
        )
        assert "invalid_source_handle" in codes(validate_graph(graph))


class TestCycleDetection:
    def test_simple_cycle_is_detected(self):
        graph = make_graph(
            [
                {"id": "a", "type": "input"},
                {"id": "b", "type": "json_transform", "config": {"mapping": {"x": 1}}},
                {"id": "c", "type": "json_transform", "config": {"mapping": {"x": 2}}},
                {"id": "d", "type": "output"},
            ],
            [
                {"id": "e0", "source": "a", "target": "b"},
                {"id": "e1", "source": "b", "target": "c"},
                {"id": "e2", "source": "c", "target": "b"},
                {"id": "e3", "source": "c", "target": "d"},
            ],
        )
        result = validate_graph(graph)
        assert not result.valid
        assert "cycle_detected" in codes(result)

    def test_long_cycle_is_detected(self):
        nodes = [{"id": "start", "type": "input"}]
        edges = [{"id": "e-start", "source": "start", "target": "n0"}]
        for index in range(6):
            nodes.append(
                {
                    "id": f"n{index}",
                    "type": "json_transform",
                    "config": {"mapping": {"i": index}},
                }
            )
            edges.append(
                {
                    "id": f"e{index}",
                    "source": f"n{index}",
                    "target": f"n{(index + 1) % 6}",
                }
            )
        assert "cycle_detected" in codes(validate_graph(make_graph(nodes, edges)))

    def test_allow_cycles_flag_still_refuses_to_run(self):
        graph = make_graph(
            [
                {"id": "a", "type": "input"},
                {"id": "b", "type": "json_transform", "config": {"mapping": {"x": 1}}},
                {"id": "c", "type": "json_transform", "config": {"mapping": {"x": 2}}},
            ],
            [
                {"id": "e0", "source": "a", "target": "b"},
                {"id": "e1", "source": "b", "target": "c"},
                {"id": "e2", "source": "c", "target": "b"},
            ],
            {"allow_cycles": True},
        )
        result = validate_graph(graph)
        assert not result.valid
        assert "cycles_unsupported" in codes(result)

    def test_diamond_is_not_a_cycle(self):
        graph = _diamond_graph()
        result = validate_graph(graph)
        assert result.valid, [i.message for i in result.errors]
        assert WorkflowGraphAnalyzer(graph).find_cycles() == []


class TestOrdering:
    def test_execution_layers_respect_dependencies(self):
        analyzer = WorkflowGraphAnalyzer(_diamond_graph())
        layers = analyzer.execution_layers()
        flat = [node for layer in layers for node in layer]
        assert flat.index("start") < flat.index("left")
        assert flat.index("start") < flat.index("right")
        assert flat.index("left") < flat.index("join")
        assert flat.index("right") < flat.index("join")
        # left and right have no dependency on each other, so they share a layer
        assert {"left", "right"} in [set(layer) for layer in layers]

    def test_topological_order_covers_every_node(self):
        analyzer = WorkflowGraphAnalyzer(_diamond_graph())
        assert set(analyzer.topological_order()) == set(analyzer.nodes)

    def test_ancestors_are_transitive(self):
        analyzer = WorkflowGraphAnalyzer(_diamond_graph())
        ancestors = analyzer.ancestors()
        assert ancestors["join"] == {"start", "left", "right"}
        assert ancestors["start"] == set()

    def test_reference_to_non_upstream_node_is_rejected(self):
        graph = make_graph(
            [
                {"id": "start", "type": "input"},
                {"id": "a", "type": "json_transform", "config": {"mapping": {"x": 1}}},
                {
                    "id": "b",
                    "type": "json_transform",
                    "config": {"mapping": {"y": "{{ nodes.a.x }}"}},
                },
                {"id": "out", "type": "output"},
            ],
            [
                # b does NOT depend on a, so it cannot read a's output.
                {"id": "e1", "source": "start", "target": "a"},
                {"id": "e2", "source": "start", "target": "b"},
                {"id": "e3", "source": "b", "target": "out"},
            ],
        )
        assert "reference_not_upstream" in codes(validate_graph(graph))

    def test_reference_to_unknown_node_is_rejected(self):
        graph = make_graph(
            [
                {"id": "start", "type": "input"},
                {
                    "id": "b",
                    "type": "json_transform",
                    "config": {"mapping": {"y": "{{ nodes.nope.x }}"}},
                },
                {"id": "out", "type": "output"},
            ],
            [
                {"id": "e1", "source": "start", "target": "b"},
                {"id": "e2", "source": "b", "target": "out"},
            ],
        )
        assert "unknown_reference" in codes(validate_graph(graph))

    def test_orphan_node_is_a_warning_not_an_error(self):
        graph = make_graph(
            [
                {"id": "start", "type": "input"},
                {"id": "out", "type": "output"},
                {"id": "island", "type": "json_transform", "config": {"mapping": {"x": 1}}},
            ],
            [{"id": "e1", "source": "start", "target": "out"}],
        )
        result = validate_graph(graph)
        assert result.valid
        assert "orphan_node" in warning_codes(result)


def _diamond_graph() -> WorkflowGraph:
    return make_graph(
        [
            {"id": "start", "type": "input"},
            {"id": "left", "type": "json_transform", "config": {"mapping": {"side": "L"}}},
            {"id": "right", "type": "json_transform", "config": {"mapping": {"side": "R"}}},
            {
                "id": "join",
                "type": "json_transform",
                "config": {
                    "mapping": {
                        "left": "{{ nodes.left.side }}",
                        "right": "{{ nodes.right.side }}",
                    }
                },
            },
            {"id": "out", "type": "output", "config": {"value": "{{ nodes.join.left }}"}},
        ],
        [
            {"id": "e1", "source": "start", "target": "left"},
            {"id": "e2", "source": "start", "target": "right"},
            {"id": "e3", "source": "left", "target": "join"},
            {"id": "e4", "source": "right", "target": "join"},
            {"id": "e5", "source": "join", "target": "out"},
        ],
    )
