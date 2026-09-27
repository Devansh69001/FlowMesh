"""Input node -- the workflow trigger.

Exactly one per workflow.  It publishes the trigger payload as its output and
optionally enforces a light schema so a bad payload fails at the edge of the
system with a clear message, instead of three nodes downstream.
"""

from __future__ import annotations

from typing import Any

from backend.engine.context import ExecutionContext
from backend.engine.errors import WorkflowValidationError
from backend.enums import NodeType
from backend.nodes.base import (
    ConfigIssue,
    NodeHandler,
    NodeInput,
    NodeResult,
    issue,
)
from backend.schemas.workflow import NodeDefinition

SUPPORTED_FIELD_TYPES = ("string", "number", "integer", "boolean", "object", "array", "any")

_PYTHON_TYPES: dict[str, tuple[type, ...]] = {
    "string": (str,),
    "number": (int, float),
    "integer": (int,),
    "boolean": (bool,),
    "object": (dict,),
    "array": (list,),
}


class InputNode(NodeHandler):
    type = NodeType.INPUT
    label = "Input"
    description = (
        "Entry point of the workflow. Receives the trigger payload and "
        "optionally validates it against a field schema."
    )
    category = "trigger"
    accepts_input = False
    config_schema = {
        "fields": {
            "type": "array",
            "description": "Optional field schema for the trigger payload.",
            "items": {
                "name": "string",
                "type": SUPPORTED_FIELD_TYPES,
                "required": "boolean",
                "default": "any",
            },
        },
        "sample_input": {
            "type": "object",
            "description": "Example payload used by 'Run with sample input'.",
        },
        "strict": {
            "type": "boolean",
            "description": "Reject payload keys that are not declared.",
            "default": False,
        },
    }

    def validate_config(self, node: NodeDefinition) -> list[ConfigIssue]:
        issues: list[ConfigIssue] = []
        fields = node.config.get("fields", [])
        if fields is None:
            return issues
        if not isinstance(fields, list):
            return [issue("invalid_config", "'fields' must be a list", path="fields")]

        seen: set[str] = set()
        for index, spec in enumerate(fields):
            path = f"fields[{index}]"
            if not isinstance(spec, dict):
                issues.append(
                    issue("invalid_config", "each field must be an object", path=path)
                )
                continue
            name = spec.get("name")
            if not isinstance(name, str) or not name.strip():
                issues.append(
                    issue("invalid_config", "field 'name' is required", path=path)
                )
                continue
            if name in seen:
                issues.append(
                    issue(
                        "duplicate_field",
                        f"field '{name}' is declared more than once",
                        path=path,
                    )
                )
            seen.add(name)
            field_type = spec.get("type", "any")
            if field_type not in SUPPORTED_FIELD_TYPES:
                issues.append(
                    issue(
                        "invalid_config",
                        f"field '{name}' has unsupported type '{field_type}'; "
                        f"expected one of {list(SUPPORTED_FIELD_TYPES)}",
                        path=f"{path}.type",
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
        payload = inputs.trigger
        if payload is None:
            payload = config.get("sample_input") or {}

        fields = config.get("fields") or []
        if not fields:
            return NodeResult(output=payload)

        if not isinstance(payload, dict):
            raise WorkflowValidationError(
                "this workflow declares an input schema, so the trigger payload "
                f"must be a JSON object, got {type(payload).__name__}"
            )

        result: dict[str, Any] = dict(payload)
        problems: list[str] = []

        for spec in fields:
            if not isinstance(spec, dict):
                continue
            name = spec.get("name")
            if not isinstance(name, str):
                continue
            declared = spec.get("type", "any")
            required = bool(spec.get("required", False))

            if name not in result or result[name] is None:
                if "default" in spec:
                    result[name] = spec["default"]
                elif required:
                    problems.append(f"missing required field '{name}'")
                continue

            value = result[name]
            expected = _PYTHON_TYPES.get(declared)
            if expected is None:
                continue
            # bool is a subclass of int; keep the two distinct.
            if declared in {"number", "integer"} and isinstance(value, bool):
                problems.append(f"field '{name}' must be a {declared}, got boolean")
                continue
            if not isinstance(value, expected):
                problems.append(
                    f"field '{name}' must be a {declared}, got "
                    f"{type(value).__name__}"
                )

        if config.get("strict"):
            declared_names = {
                spec.get("name") for spec in fields if isinstance(spec, dict)
            }
            for key in result:
                if key not in declared_names:
                    problems.append(f"unexpected field '{key}' (strict mode)")

        if problems:
            raise WorkflowValidationError(
                "trigger payload failed input validation: " + "; ".join(problems),
                details={"problems": problems},
            )

        context.log(node.id, f"accepted trigger payload with {len(result)} field(s)")
        return NodeResult(output=result)
