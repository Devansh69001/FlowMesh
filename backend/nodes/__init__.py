"""Node registry.

Every executable capability in FlowMesh is registered here.  The registry is
closed by construction: the executor can only run a node whose type resolves
to a handler in this table, so "add a node type" is a deliberate, reviewable
code change rather than something a workflow document can do to itself.
"""

from __future__ import annotations

from backend.enums import NodeType
from backend.nodes.base import NodeHandler, NodeInput, NodeResult
from backend.nodes.condition_node import ConditionNode
from backend.nodes.http_node import HTTPRequestNode
from backend.nodes.input_node import InputNode
from backend.nodes.llm_node import LLMNode
from backend.nodes.logic_node import LogicNode
from backend.nodes.output_node import OutputNode
from backend.nodes.transform_node import JSONTransformNode
from backend.schemas.workflow import NodeTypeSpec

_REGISTRY: dict[NodeType, NodeHandler] = {
    NodeType.INPUT: InputNode(),
    NodeType.LLM: LLMNode(),
    NodeType.HTTP_REQUEST: HTTPRequestNode(),
    NodeType.JSON_TRANSFORM: JSONTransformNode(),
    NodeType.CONDITION: ConditionNode(),
    NodeType.LOGIC: LogicNode(),
    NodeType.OUTPUT: OutputNode(),
}


def get_handler(node_type: NodeType | str) -> NodeHandler | None:
    """Return the handler for a node type, or ``None`` if unsupported."""
    try:
        key = NodeType(node_type)
    except ValueError:
        return None
    return _REGISTRY.get(key)


def require_handler(node_type: NodeType | str) -> NodeHandler:
    handler = get_handler(node_type)
    if handler is None:
        from backend.engine.errors import WorkflowValidationError

        raise WorkflowValidationError(
            f"node type '{node_type}' is not supported; supported types are "
            f"{sorted(str(t) for t in _REGISTRY)}"
        )
    return handler


def list_specs() -> list[NodeTypeSpec]:
    """Machine-readable catalogue consumed by the visual editor."""
    return [handler.spec() for handler in _REGISTRY.values()]


def supported_types() -> list[str]:
    return [str(t) for t in _REGISTRY]


__all__ = [
    "NodeHandler",
    "NodeInput",
    "NodeResult",
    "get_handler",
    "list_specs",
    "require_handler",
    "supported_types",
]
