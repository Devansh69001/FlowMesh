"""Node handler contract.

A node handler is a small, stateless object with two jobs:

``validate_config``  static checks, run at save/validate time with no I/O.
``run``              execute once, with the config already template-resolved.

Handlers never touch the database, the filesystem or the cancellation flag --
the executor owns all of that.  That separation is what makes retries,
timeouts and cancellation uniform across every node type.
"""

from __future__ import annotations

import abc
from dataclasses import dataclass, field
from typing import Any

from backend.engine.context import ExecutionContext
from backend.enums import NodeType, ValidationSeverity
from backend.schemas.workflow import NodeDefinition, NodeTypeSpec


@dataclass(slots=True)
class NodeInput:
    """What a node receives from the graph."""

    upstream: dict[str, Any] = field(default_factory=dict)
    trigger: Any = None

    @property
    def primary(self) -> Any:
        """The single upstream output, or a dict of them when there are many."""
        if len(self.upstream) == 1:
            return next(iter(self.upstream.values()))
        return dict(self.upstream)


@dataclass(slots=True)
class NodeResult:
    """What a node hands back."""

    output: Any
    #: Only condition nodes set this ("true" / "false").
    branch: str | None = None
    token_usage: dict[str, Any] | None = None
    logs: list[str] = field(default_factory=list)


ConfigIssue = dict[str, Any]


def issue(
    code: str,
    message: str,
    *,
    path: str | None = None,
    severity: ValidationSeverity = ValidationSeverity.ERROR,
) -> ConfigIssue:
    return {"code": code, "message": message, "path": path, "severity": severity}


class NodeHandler(abc.ABC):
    """Base class for every node type."""

    type: NodeType
    label: str = ""
    description: str = ""
    category: str = "logic"
    output_handles: tuple[str, ...] = ("default",)
    accepts_input: bool = True
    produces_output: bool = True
    config_schema: dict[str, Any] = {}

    # -- static validation ------------------------------------------------
    def validate_config(self, node: NodeDefinition) -> list[ConfigIssue]:
        """Check a node's config without executing anything."""
        return []

    def referenced_nodes(self, node: NodeDefinition) -> set[str]:
        """Node ids this node reads from, for upstream-reachability checks."""
        from backend.engine.templating import extract_references

        return extract_references(node.config)

    # -- execution --------------------------------------------------------
    @abc.abstractmethod
    async def run(
        self,
        node: NodeDefinition,
        config: dict[str, Any],
        inputs: NodeInput,
        context: ExecutionContext,
    ) -> NodeResult:
        """Execute the node. ``config`` already has templates resolved."""

    # -- introspection ----------------------------------------------------
    def spec(self) -> NodeTypeSpec:
        return NodeTypeSpec(
            type=self.type,
            label=self.label or str(self.type),
            description=self.description,
            category=self.category,  # type: ignore[arg-type]
            config_schema=self.config_schema,
            output_handles=list(self.output_handles),
            accepts_input=self.accepts_input,
            produces_output=self.produces_output,
        )


# -- small shared helpers --------------------------------------------------
def require_string(
    config: dict[str, Any], key: str, *, allow_empty: bool = False
) -> list[ConfigIssue]:
    value = config.get(key)
    if value is None or (isinstance(value, str) and not value.strip() and not allow_empty):
        return [issue("missing_config", f"'{key}' is required", path=key)]
    if not isinstance(value, str):
        return [
            issue(
                "invalid_config",
                f"'{key}' must be a string, got {type(value).__name__}",
                path=key,
            )
        ]
    return []


def coerce_bool(value: Any, default: bool = False) -> bool:
    if isinstance(value, bool):
        return value
    if isinstance(value, str):
        return value.strip().lower() in {"1", "true", "yes", "on"}
    if isinstance(value, (int, float)):
        return bool(value)
    return default


def coerce_float(value: Any, default: float) -> float:
    try:
        return float(value)
    except (TypeError, ValueError):
        return default


def coerce_int(value: Any, default: int) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        return default
