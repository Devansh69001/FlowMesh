"""JSON Transform node -- declarative reshaping plus optional validation.

Reshaping is the most common thing between two systems, and it is also where
people reach for ``eval``.  Here it is declarative instead:

``mapping``   an output object whose leaves are templates or expressions
``pick``      keep only these keys from the input
``omit``      drop these keys
``rename``    ``{"old": "new"}``
``defaults``  fill in missing keys
``schema``    validate the result: types, required-ness, enums, ranges

Everything is data.  The only executable surface is the AST sandbox used by
``{{= ... }}`` expressions inside ``mapping``.
"""

from __future__ import annotations

from typing import Any

from backend.engine.context import ExecutionContext
from backend.engine.errors import TransformError
from backend.enums import NodeType
from backend.nodes.base import ConfigIssue, NodeHandler, NodeInput, NodeResult, issue
from backend.schemas.workflow import NodeDefinition

SUPPORTED_TYPES = ("string", "number", "integer", "boolean", "object", "array", "any")

_PYTHON_TYPES: dict[str, tuple[type, ...]] = {
    "string": (str,),
    "number": (int, float),
    "integer": (int,),
    "boolean": (bool,),
    "object": (dict,),
    "array": (list,),
}


class JSONTransformNode(NodeHandler):
    type = NodeType.JSON_TRANSFORM
    label = "JSON Transform"
    description = (
        "Reshapes JSON declaratively (mapping / pick / omit / rename / "
        "defaults) and can validate the result against a field schema."
    )
    category = "logic"
    config_schema = {
        "source": {
            "type": "string",
            "description": "Template for the base object. Defaults to the upstream output.",
        },
        "mapping": {
            "type": "object",
            "description": "Output shape; leaves may be {{ refs }} or {{= expressions }}.",
        },
        "pick": {"type": "array"},
        "omit": {"type": "array"},
        "rename": {"type": "object"},
        "defaults": {"type": "object"},
        "schema": {
            "type": "object",
            "description": (
                "Per-field rules: {type, required, enum, min, max, min_length, "
                "max_length}."
            ),
        },
        "on_invalid": {
            "type": "string",
            "enum": ["fail", "annotate"],
            "default": "fail",
            "description": "'annotate' returns _valid/_errors instead of failing.",
        },
    }

    def validate_config(self, node: NodeDefinition) -> list[ConfigIssue]:
        config = node.config
        issues: list[ConfigIssue] = []

        operations = ("mapping", "pick", "omit", "rename", "defaults", "schema")
        if not any(config.get(op) for op in operations):
            issues.append(
                issue(
                    "empty_transform",
                    "a transform needs at least one of: "
                    f"{', '.join(operations)}",
                )
            )

        for key in ("mapping", "rename", "defaults", "schema"):
            value = config.get(key)
            if value is not None and not isinstance(value, dict):
                issues.append(
                    issue("invalid_config", f"'{key}' must be an object", path=key)
                )
        for key in ("pick", "omit"):
            value = config.get(key)
            if value is not None and not isinstance(value, list):
                issues.append(
                    issue("invalid_config", f"'{key}' must be a list", path=key)
                )

        schema = config.get("schema")
        if isinstance(schema, dict):
            for field_name, rule in schema.items():
                path = f"schema.{field_name}"
                if not isinstance(rule, dict):
                    issues.append(
                        issue(
                            "invalid_config",
                            "each schema entry must be an object",
                            path=path,
                        )
                    )
                    continue
                declared = rule.get("type", "any")
                if declared not in SUPPORTED_TYPES:
                    issues.append(
                        issue(
                            "invalid_config",
                            f"unsupported type '{declared}'; expected one of "
                            f"{list(SUPPORTED_TYPES)}",
                            path=f"{path}.type",
                        )
                    )
                enum = rule.get("enum")
                if enum is not None and not isinstance(enum, list):
                    issues.append(
                        issue("invalid_config", "'enum' must be a list", path=f"{path}.enum")
                    )

        on_invalid = config.get("on_invalid", "fail")
        if on_invalid not in ("fail", "annotate"):
            issues.append(
                issue(
                    "invalid_config",
                    "on_invalid must be 'fail' or 'annotate'",
                    path="on_invalid",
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
        # ``source`` and ``mapping`` templates are already resolved by the
        # executor, so this method is pure data manipulation.
        base: Any = config.get("source", inputs.primary)

        if "mapping" in config and config["mapping"] is not None:
            result: Any = config["mapping"]
        else:
            result = base

        if not isinstance(result, dict):
            if config.get("pick") or config.get("omit") or config.get("rename"):
                raise TransformError(
                    "pick / omit / rename need an object to work on, got "
                    f"{type(result).__name__}"
                )
            return NodeResult(output=result)

        result = dict(result)

        pick = config.get("pick")
        if isinstance(pick, list) and pick:
            result = {k: v for k, v in result.items() if k in set(map(str, pick))}

        omit = config.get("omit")
        if isinstance(omit, list) and omit:
            result = {k: v for k, v in result.items() if k not in set(map(str, omit))}

        rename = config.get("rename")
        if isinstance(rename, dict) and rename:
            for old, new in rename.items():
                if old in result:
                    result[str(new)] = result.pop(old)

        defaults = config.get("defaults")
        if isinstance(defaults, dict):
            for key, value in defaults.items():
                if result.get(key) is None:
                    result[key] = value

        schema = config.get("schema")
        if isinstance(schema, dict) and schema:
            errors = validate_against_schema(result, schema)
            if errors:
                if config.get("on_invalid", "fail") == "annotate":
                    result["_valid"] = False
                    result["_errors"] = errors
                else:
                    raise TransformError(
                        "transformed payload failed validation: "
                        + "; ".join(errors),
                        details={"errors": errors},
                    )
            elif config.get("on_invalid") == "annotate":
                result["_valid"] = True
                result["_errors"] = []

        context.log(node.id, f"produced {len(result)} field(s)")
        return NodeResult(output=result)


def validate_against_schema(
    payload: dict[str, Any], schema: dict[str, Any]
) -> list[str]:
    """Return a list of human-readable validation errors (empty when valid)."""
    errors: list[str] = []

    for field_name, rule in schema.items():
        if not isinstance(rule, dict):
            continue
        required = bool(rule.get("required", False))
        present = field_name in payload and payload[field_name] is not None

        if not present:
            if required:
                errors.append(f"'{field_name}' is required but missing")
            continue

        value = payload[field_name]
        declared = rule.get("type", "any")
        expected = _PYTHON_TYPES.get(declared)
        if expected is not None:
            if declared in {"number", "integer"} and isinstance(value, bool):
                errors.append(f"'{field_name}' must be a {declared}, got boolean")
                continue
            if not isinstance(value, expected):
                errors.append(
                    f"'{field_name}' must be a {declared}, got "
                    f"{type(value).__name__}"
                )
                continue

        enum = rule.get("enum")
        if isinstance(enum, list) and enum and value not in enum:
            errors.append(
                f"'{field_name}' must be one of {enum}, got {value!r}"
            )

        if isinstance(value, (int, float)) and not isinstance(value, bool):
            minimum, maximum = rule.get("min"), rule.get("max")
            if isinstance(minimum, (int, float)) and value < minimum:
                errors.append(f"'{field_name}' must be >= {minimum}, got {value}")
            if isinstance(maximum, (int, float)) and value > maximum:
                errors.append(f"'{field_name}' must be <= {maximum}, got {value}")

        if isinstance(value, (str, list)):
            min_length, max_length = rule.get("min_length"), rule.get("max_length")
            if isinstance(min_length, int) and len(value) < min_length:
                errors.append(
                    f"'{field_name}' must have at least {min_length} item(s)/char(s)"
                )
            if isinstance(max_length, int) and len(value) > max_length:
                errors.append(
                    f"'{field_name}' must have at most {max_length} item(s)/char(s)"
                )

    return errors
