"""Condition node -- the branch point.

Two authoring styles, both evaluated through the AST sandbox (never
``eval``):

``rules``       a list of ``{left, operator, right}`` objects combined with
                ``match: all|any``.  This is what the visual editor writes.
``expression``  a raw sandboxed expression for power users.

The node emits a boolean and the executor activates only the matching
``true`` / ``false`` handle.  Nodes downstream of the untaken branch are
marked ``SKIPPED`` rather than failed.
"""

from __future__ import annotations

from typing import Any

from backend.engine.context import ExecutionContext
from backend.engine.errors import NodeConfigurationError, TransformError
from backend.engine.expressions import SafeExpression
from backend.enums import NodeType
from backend.nodes.base import ConfigIssue, NodeHandler, NodeInput, NodeResult, issue
from backend.schemas.workflow import NodeDefinition

OPERATORS = (
    "eq",
    "ne",
    "gt",
    "gte",
    "lt",
    "lte",
    "contains",
    "not_contains",
    "starts_with",
    "ends_with",
    "in",
    "not_in",
    "is_empty",
    "is_not_empty",
    "matches",
)

UNARY_OPERATORS = {"is_empty", "is_not_empty"}


class ConditionNode(NodeHandler):
    type = NodeType.CONDITION
    label = "Condition"
    description = (
        "Branches the workflow. Emits on the 'true' or 'false' handle; the "
        "untaken branch is skipped, not failed."
    )
    category = "logic"
    output_handles = ("true", "false")
    config_schema = {
        "mode": {"type": "string", "enum": ["rules", "expression"], "default": "rules"},
        "match": {"type": "string", "enum": ["all", "any"], "default": "all"},
        "rules": {
            "type": "array",
            "description": "[{left, operator, right}] -- left/right may be templates.",
        },
        "expression": {
            "type": "string",
            "widget": "textarea",
            "description": "Sandboxed expression, e.g. score > 0.8 and label == 'billing'.",
        },
    }

    def validate_config(self, node: NodeDefinition) -> list[ConfigIssue]:
        config = node.config
        issues: list[ConfigIssue] = []
        mode = config.get("mode", "rules")

        if mode not in ("rules", "expression"):
            issues.append(
                issue("invalid_config", "mode must be 'rules' or 'expression'", path="mode")
            )
            return issues

        if mode == "expression":
            expression = config.get("expression")
            if not isinstance(expression, str) or not expression.strip():
                issues.append(
                    issue(
                        "missing_config",
                        "expression mode requires a non-empty expression",
                        path="expression",
                    )
                )
            elif "{{" not in expression:
                # A literal expression can be compiled right now; a templated
                # one is compiled at run time.
                try:
                    SafeExpression(expression)
                except (TransformError, Exception) as exc:
                    issues.append(
                        issue(
                            "invalid_expression",
                            f"expression rejected by the sandbox: {exc}",
                            path="expression",
                        )
                    )
            return issues

        rules = config.get("rules")
        if not isinstance(rules, list) or not rules:
            issues.append(
                issue(
                    "missing_config",
                    "rules mode requires at least one rule",
                    path="rules",
                )
            )
            return issues

        match = config.get("match", "all")
        if match not in ("all", "any"):
            issues.append(
                issue("invalid_config", "match must be 'all' or 'any'", path="match")
            )

        for index, rule in enumerate(rules):
            path = f"rules[{index}]"
            if not isinstance(rule, dict):
                issues.append(
                    issue("invalid_config", "each rule must be an object", path=path)
                )
                continue
            operator = rule.get("operator")
            if operator not in OPERATORS:
                issues.append(
                    issue(
                        "invalid_operator",
                        f"unsupported operator '{operator}'; expected one of "
                        f"{list(OPERATORS)}",
                        path=f"{path}.operator",
                    )
                )
            if "left" not in rule:
                issues.append(
                    issue("missing_config", "rule needs a 'left' value", path=f"{path}.left")
                )
            if operator not in UNARY_OPERATORS and "right" not in rule:
                issues.append(
                    issue(
                        "missing_config",
                        f"operator '{operator}' needs a 'right' value",
                        path=f"{path}.right",
                    )
                )
        return issues

    def referenced_nodes(self, node: NodeDefinition) -> set[str]:
        from backend.engine.templating import extract_references
        from backend.nodes.logic_node import expression_node_references

        return extract_references(node.config) | expression_node_references(
            [node.config.get("expression")]
        )

    async def run(
        self,
        node: NodeDefinition,
        config: dict[str, Any],
        inputs: NodeInput,
        context: ExecutionContext,
    ) -> NodeResult:
        mode = config.get("mode", "rules")

        if mode == "expression":
            expression = config.get("expression")
            if not isinstance(expression, str) or not expression.strip():
                raise NodeConfigurationError("condition expression is empty")
            resolver = context.resolver()
            result = bool(SafeExpression(expression).evaluate(resolver.variables()))
            details: list[dict[str, Any]] = [
                {"expression": expression, "result": result}
            ]
        else:
            rules = config.get("rules") or []
            if not rules:
                raise NodeConfigurationError("condition has no rules")
            match = config.get("match", "all")
            details = []
            outcomes: list[bool] = []
            for rule in rules:
                outcome = _evaluate_rule(rule)
                outcomes.append(outcome)
                details.append(
                    {
                        "left": _preview(rule.get("left")),
                        "operator": rule.get("operator"),
                        "right": _preview(rule.get("right")),
                        "result": outcome,
                    }
                )
            result = all(outcomes) if match == "all" else any(outcomes)

        branch = "true" if result else "false"
        context.log(node.id, f"condition evaluated to {result} -> '{branch}' branch")
        return NodeResult(
            output={"result": result, "branch": branch, "evaluated": details},
            branch=branch,
        )


def _evaluate_rule(rule: dict[str, Any]) -> bool:
    operator = rule.get("operator")
    left = rule.get("left")
    right = rule.get("right")

    if operator == "is_empty":
        return left is None or left == "" or left == [] or left == {}
    if operator == "is_not_empty":
        return not (left is None or left == "" or left == [] or left == {})
    if operator == "eq":
        return _loose_equal(left, right)
    if operator == "ne":
        return not _loose_equal(left, right)
    if operator in ("gt", "gte", "lt", "lte"):
        left_n, right_n = _as_number(left), _as_number(right)
        return {
            "gt": left_n > right_n,
            "gte": left_n >= right_n,
            "lt": left_n < right_n,
            "lte": left_n <= right_n,
        }[operator]
    if operator == "contains":
        return _contains(left, right)
    if operator == "not_contains":
        return not _contains(left, right)
    if operator == "starts_with":
        return str(left).lower().startswith(str(right).lower())
    if operator == "ends_with":
        return str(left).lower().endswith(str(right).lower())
    if operator == "in":
        return _contains(right, left)
    if operator == "not_in":
        return not _contains(right, left)
    if operator == "matches":
        import re

        pattern = str(right)
        if len(pattern) > 200:
            from backend.engine.errors import SecurityError

            raise SecurityError("regex pattern too long")
        try:
            return re.search(pattern, str(left)[:20_000]) is not None
        except re.error as exc:
            raise TransformError(f"invalid regex '{pattern}': {exc}") from exc

    raise NodeConfigurationError(f"unsupported operator '{operator}'")


def _loose_equal(left: Any, right: Any) -> bool:
    if isinstance(left, str) and isinstance(right, str):
        return left.strip().lower() == right.strip().lower()
    if isinstance(left, bool) or isinstance(right, bool):
        return bool(left) == bool(right)
    if isinstance(left, (int, float)) and isinstance(right, str):
        try:
            return float(left) == float(right)
        except ValueError:
            return False
    if isinstance(right, (int, float)) and isinstance(left, str):
        try:
            return float(left) == float(right)
        except ValueError:
            return False
    return left == right


def _contains(haystack: Any, needle: Any) -> bool:
    if haystack is None:
        return False
    if isinstance(haystack, str):
        return str(needle).lower() in haystack.lower()
    if isinstance(haystack, (list, tuple, set)):
        return any(_loose_equal(item, needle) for item in haystack)
    if isinstance(haystack, dict):
        return needle in haystack
    return False


def _as_number(value: Any) -> float:
    if isinstance(value, bool):
        return float(value)
    if isinstance(value, (int, float)):
        return float(value)
    if isinstance(value, str):
        try:
            return float(value.strip())
        except ValueError as exc:
            raise TransformError(
                f"cannot compare '{value}' numerically"
            ) from exc
    raise TransformError(f"cannot compare {type(value).__name__} numerically")


def _preview(value: Any) -> Any:
    if isinstance(value, str) and len(value) > 120:
        return value[:120] + "..."
    if isinstance(value, (dict, list)):
        return f"<{type(value).__name__} of {len(value)}>"
    return value
