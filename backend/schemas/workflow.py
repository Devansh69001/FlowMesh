"""Pydantic models describing the workflow document.

A workflow is a JSON document with three top-level keys::

    {"nodes": [...], "edges": [...], "settings": {...}}

These models are the single source of truth for what a valid document looks
like; the API, the engine and the on-disk examples in ``workflows/`` all
validate against them.
"""

from __future__ import annotations

import re
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from backend.config import settings
from backend.enums import ErrorCategory, NodeType, ValidationSeverity

NODE_ID_PATTERN = re.compile(r"^[A-Za-z][A-Za-z0-9_\-]{0,63}$")

#: Handles a condition node can emit on.  Every other node type uses
#: ``default``.
CONDITION_HANDLES = ("true", "false")


class Position(BaseModel):
    """Canvas coordinates. Purely cosmetic; the engine ignores them."""

    model_config = ConfigDict(extra="forbid")

    x: float = 0.0
    y: float = 0.0


class RetryPolicy(BaseModel):
    """Per-node retry configuration."""

    model_config = ConfigDict(extra="forbid")

    max_attempts: int = Field(
        default=1, ge=1, description="Total attempts including the first one."
    )
    backoff_seconds: float = Field(default=0.5, ge=0.0, le=60.0)
    backoff_multiplier: float = Field(default=2.0, ge=1.0, le=10.0)
    max_backoff_seconds: float = Field(default=30.0, ge=0.0, le=300.0)
    #: Only these failure categories are retried.  Security and validation
    #: failures are deterministic -- retrying them just wastes time.
    retry_on: list[ErrorCategory] = Field(
        default_factory=lambda: [
            ErrorCategory.NETWORK,
            ErrorCategory.TIMEOUT,
            ErrorCategory.PROVIDER,
            ErrorCategory.INTERNAL,
        ]
    )

    @field_validator("max_attempts")
    @classmethod
    def _cap_attempts(cls, v: int) -> int:
        if v > settings.max_retry_attempts:
            raise ValueError(
                f"max_attempts cannot exceed {settings.max_retry_attempts}"
            )
        return v

    def delay_for(self, attempt: int) -> float:
        """Exponential backoff delay before ``attempt`` (1-based)."""
        delay = self.backoff_seconds * (self.backoff_multiplier ** (attempt - 1))
        return min(delay, self.max_backoff_seconds)


class NodeDefinition(BaseModel):
    """One unit of work in the graph."""

    model_config = ConfigDict(extra="forbid")

    id: str
    type: NodeType
    name: str = ""
    position: Position = Field(default_factory=Position)
    config: dict[str, Any] = Field(default_factory=dict)
    retry: RetryPolicy = Field(default_factory=RetryPolicy)
    timeout_seconds: float | None = Field(default=None, gt=0.0)
    #: When true a failure is recorded but downstream nodes still run with a
    #: null output instead of the run being failed.
    continue_on_error: bool = False

    @field_validator("id")
    @classmethod
    def _validate_id(cls, v: str) -> str:
        if not NODE_ID_PATTERN.match(v):
            raise ValueError(
                f"node id '{v}' is invalid: must start with a letter and contain "
                "only letters, digits, '_' or '-' (max 64 chars)"
            )
        return v

    @field_validator("timeout_seconds")
    @classmethod
    def _cap_timeout(cls, v: float | None) -> float | None:
        if v is not None and v > settings.max_node_timeout_seconds:
            raise ValueError(
                f"timeout_seconds cannot exceed {settings.max_node_timeout_seconds}"
            )
        return v

    @model_validator(mode="after")
    def _default_name(self) -> NodeDefinition:
        if not self.name:
            object.__setattr__(self, "name", self.id)
        return self

    @property
    def effective_timeout(self) -> float:
        return self.timeout_seconds or settings.default_node_timeout_seconds


class EdgeDefinition(BaseModel):
    """A directed dependency between two nodes."""

    model_config = ConfigDict(extra="forbid")

    id: str = ""
    source: str
    target: str
    #: ``default`` for most nodes; ``true`` / ``false`` for condition nodes.
    source_handle: str = "default"
    target_handle: str = "in"
    label: str = ""

    @model_validator(mode="after")
    def _default_id(self) -> EdgeDefinition:
        if not self.id:
            object.__setattr__(
                self, "id", f"{self.source}:{self.source_handle}->{self.target}"
            )
        return self


class WorkflowSettings(BaseModel):
    """Run-level knobs."""

    model_config = ConfigDict(extra="forbid")

    max_parallelism: int = Field(default=4, ge=1)
    execution_timeout_seconds: float = Field(default=300.0, gt=0.0)
    #: When true the first unrecovered node failure fails the whole run.
    fail_fast: bool = True
    #: Cycles are rejected by default.  There is no supported execution
    #: semantics for them, so this exists only to make the intent explicit.
    allow_cycles: bool = False
    tags: list[str] = Field(default_factory=list)

    @field_validator("max_parallelism")
    @classmethod
    def _cap_parallelism(cls, v: int) -> int:
        return min(v, settings.max_parallelism)

    @field_validator("execution_timeout_seconds")
    @classmethod
    def _cap_workflow_timeout(cls, v: float) -> float:
        if v > settings.max_workflow_timeout_seconds:
            raise ValueError(
                "execution_timeout_seconds cannot exceed "
                f"{settings.max_workflow_timeout_seconds}"
            )
        return v


class WorkflowGraph(BaseModel):
    """The complete workflow document."""

    model_config = ConfigDict(extra="forbid")

    nodes: list[NodeDefinition] = Field(default_factory=list)
    edges: list[EdgeDefinition] = Field(default_factory=list)
    settings: WorkflowSettings = Field(default_factory=WorkflowSettings)

    @field_validator("nodes")
    @classmethod
    def _cap_nodes(cls, v: list[NodeDefinition]) -> list[NodeDefinition]:
        if len(v) > settings.max_nodes_per_workflow:
            raise ValueError(
                f"a workflow may contain at most {settings.max_nodes_per_workflow} nodes"
            )
        return v

    def node_map(self) -> dict[str, NodeDefinition]:
        return {n.id: n for n in self.nodes}


class ValidationIssue(BaseModel):
    """A single problem found by the validator."""

    severity: ValidationSeverity = ValidationSeverity.ERROR
    code: str
    message: str
    node_id: str | None = None
    edge_id: str | None = None
    path: str | None = None


class ValidationResult(BaseModel):
    valid: bool
    issues: list[ValidationIssue] = Field(default_factory=list)
    #: Nodes grouped into topological layers; each layer may run in parallel.
    execution_layers: list[list[str]] = Field(default_factory=list)
    node_count: int = 0
    edge_count: int = 0

    @property
    def errors(self) -> list[ValidationIssue]:
        return [i for i in self.issues if i.severity == ValidationSeverity.ERROR]

    @property
    def warnings(self) -> list[ValidationIssue]:
        return [i for i in self.issues if i.severity == ValidationSeverity.WARNING]


# --------------------------------------------------------------------------
# API request / response bodies
# --------------------------------------------------------------------------
class WorkflowCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str = Field(min_length=1, max_length=200)
    description: str = Field(default="", max_length=2000)
    graph: WorkflowGraph = Field(default_factory=WorkflowGraph)


class WorkflowUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str | None = Field(default=None, min_length=1, max_length=200)
    description: str | None = Field(default=None, max_length=2000)
    graph: WorkflowGraph | None = None


class WorkflowRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: str
    name: str
    description: str
    version: int
    graph: WorkflowGraph
    created_at: Any
    updated_at: Any


class WorkflowSummary(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: str
    name: str
    description: str
    version: int
    node_count: int = 0
    edge_count: int = 0
    created_at: Any
    updated_at: Any


class ValidateRequest(BaseModel):
    """Validate an arbitrary graph without persisting it."""

    model_config = ConfigDict(extra="forbid")

    graph: WorkflowGraph


class NodeTypeSpec(BaseModel):
    """Machine-readable description of a node type, consumed by the editor."""

    type: NodeType
    label: str
    description: str
    category: Literal["trigger", "model", "integration", "logic", "output"]
    config_schema: dict[str, Any] = Field(default_factory=dict)
    output_handles: list[str] = Field(default_factory=lambda: ["default"])
    accepts_input: bool = True
    produces_output: bool = True
