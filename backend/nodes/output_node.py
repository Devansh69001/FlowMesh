"""Output node -- the workflow's result payload.

A workflow may have several output nodes (one per branch of a condition, for
example).  Whichever ones actually execute contribute to the run's final
output; when more than one runs, the results are keyed by node id.
"""

from __future__ import annotations

from typing import Any

from backend.engine.context import ExecutionContext
from backend.enums import NodeType, ValidationSeverity
from backend.nodes.base import ConfigIssue, NodeHandler, NodeInput, NodeResult, issue
from backend.schemas.workflow import NodeDefinition


class OutputNode(NodeHandler):
    type = NodeType.OUTPUT
    label = "Output"
    description = (
        "Terminal node. Shapes the run's final result payload from upstream "
        "node outputs."
    )
    category = "output"
    produces_output = False
    config_schema = {
        "mapping": {
            "type": "object",
            "description": "Result shape; leaves may be {{ refs }} or {{= expressions }}.",
        },
        "value": {
            "type": "string",
            "widget": "textarea",
            "description": "Single template. Ignored when 'mapping' is set.",
        },
        "label": {
            "type": "string",
            "description": "Human label for this outcome, e.g. 'escalated'.",
        },
    }

    def validate_config(self, node: NodeDefinition) -> list[ConfigIssue]:
        config = node.config
        issues: list[ConfigIssue] = []
        mapping = config.get("mapping")
        if mapping is not None and not isinstance(mapping, dict):
            issues.append(
                issue("invalid_config", "'mapping' must be an object", path="mapping")
            )
        value = config.get("value")
        if value is not None and not isinstance(value, str):
            issues.append(
                issue("invalid_config", "'value' must be a string template", path="value")
            )
        if mapping is None and value is None:
            issues.append(
                issue(
                    "implicit_output",
                    "no 'mapping' or 'value' set; the upstream output will be "
                    "returned unchanged",
                    path="mapping",
                    severity=ValidationSeverity.WARNING,
                )
            )
        return issues

    async def run(
        self,
        node: NodeDefinition,
        config: dict[str, Any],
        inputs: NodeInput,
        context: ExecutionContext,
    ) -> NodeResult:
        if config.get("mapping") is not None:
            payload: Any = config["mapping"]
        elif config.get("value") is not None:
            payload = config["value"]
        else:
            payload = inputs.primary

        label = config.get("label")
        if label:
            context.log(node.id, f"emitting result '{label}'")

        result = {"label": label, "payload": payload} if label else payload
        return NodeResult(output=result)
