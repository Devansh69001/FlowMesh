"""Logic node -- computed fields via the AST sandbox.

This is the "code node" that platforms like this always end up needing, minus
the arbitrary code execution.  It evaluates named expressions against the
run's state and returns them as an object::

    {"expressions": {
        "total":    "price * quantity",
        "is_vip":   "spend > 10000",
        "initials": "upper(slice(name, 0, 1))"
     }}

No ``eval``, no ``exec``, no imports, no attribute access, no filesystem, no
network.  See ``backend/engine/expressions.py`` for the enforcement.
"""

from __future__ import annotations

import re
from typing import Any

from backend.engine.context import ExecutionContext
from backend.engine.errors import NodeConfigurationError, TransformError
from backend.engine.expressions import SAFE_FUNCTIONS, SafeExpression
from backend.enums import NodeType
from backend.nodes.base import ConfigIssue, NodeHandler, NodeInput, NodeResult, issue
from backend.schemas.workflow import NodeDefinition

MAX_EXPRESSIONS = 32


class LogicNode(NodeHandler):
    type = NodeType.LOGIC
    label = "Logic"
    description = (
        "Computes fields with sandboxed expressions. No eval/exec, no imports, "
        "no attribute access, no I/O."
    )
    category = "logic"
    config_schema = {
        "expressions": {
            "type": "object",
            "description": "{output_field: expression}. Evaluated in order.",
        },
        "expression": {
            "type": "string",
            "widget": "textarea",
            "description": "Single expression; result is returned under 'result'.",
        },
        "available_functions": {
            "type": "info",
            "value": sorted(SAFE_FUNCTIONS),
        },
    }

    def validate_config(self, node: NodeDefinition) -> list[ConfigIssue]:
        config = node.config
        issues: list[ConfigIssue] = []
        expressions = config.get("expressions")
        single = config.get("expression")

        if not expressions and not single:
            return [
                issue(
                    "missing_config",
                    "a logic node needs 'expressions' or 'expression'",
                    path="expressions",
                )
            ]

        if expressions is not None:
            if not isinstance(expressions, dict):
                return [
                    issue(
                        "invalid_config",
                        "'expressions' must be an object of {name: expression}",
                        path="expressions",
                    )
                ]
            if len(expressions) > MAX_EXPRESSIONS:
                issues.append(
                    issue(
                        "too_many_expressions",
                        f"a logic node may define at most {MAX_EXPRESSIONS} "
                        "expressions",
                        path="expressions",
                    )
                )
            for name, source in expressions.items():
                issues += _check_expression(source, f"expressions.{name}")

        if single is not None:
            issues += _check_expression(single, "expression")
        return issues

    def referenced_nodes(self, node: NodeDefinition) -> set[str]:
        from backend.engine.templating import extract_references

        expressions = node.config.get("expressions")
        sources = list(expressions.values()) if isinstance(expressions, dict) else []
        sources.append(node.config.get("expression"))
        return extract_references(node.config) | expression_node_references(sources)

    async def run(
        self,
        node: NodeDefinition,
        config: dict[str, Any],
        inputs: NodeInput,
        context: ExecutionContext,
    ) -> NodeResult:
        # Expressions are read from the *raw* config: they are code-like and
        # must not be produced by string interpolation.
        raw = node.config
        expressions = raw.get("expressions")
        single = raw.get("expression")

        resolver = context.resolver()
        variables = resolver.variables()
        variables["upstream"] = inputs.primary

        results: dict[str, Any] = {}

        if isinstance(expressions, dict):
            for name, source in expressions.items():
                if not isinstance(source, str):
                    raise NodeConfigurationError(
                        f"expression '{name}' must be a string"
                    )
                try:
                    value = SafeExpression(source).evaluate(variables)
                except TransformError as exc:
                    raise TransformError(
                        f"expression '{name}' failed: {exc.message}"
                    ) from exc
                results[str(name)] = value
                # Later expressions can build on earlier ones.
                variables[str(name)] = value

        if isinstance(single, str) and single.strip():
            results["result"] = SafeExpression(single).evaluate(variables)

        if not results:
            raise NodeConfigurationError("logic node produced no expressions to run")

        context.log(node.id, f"evaluated {len(results)} expression(s)")
        return NodeResult(output=results)


def _check_expression(source: Any, path: str) -> list[ConfigIssue]:
    if not isinstance(source, str) or not source.strip():
        return [issue("invalid_config", "expression must be a non-empty string", path=path)]
    try:
        SafeExpression(source)
    except Exception as exc:
        return [
            issue(
                "invalid_expression",
                f"expression rejected by the sandbox: {exc}",
                path=path,
            )
        ]
    return []


_NODE_SUBSCRIPT = re.compile(r"nodes\s*\[\s*['\"]([A-Za-z][A-Za-z0-9_\-]*)['\"]\s*\]")


def expression_node_references(sources) -> set[str]:
    """Find nodes['id'] lookups inside raw expression sources."""
    found: set[str] = set()
    for source in sources:
        if isinstance(source, str):
            found.update(_NODE_SUBSCRIPT.findall(source))
    return found
