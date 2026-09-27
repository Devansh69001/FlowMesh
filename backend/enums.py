"""Shared enumerations for node types, execution states and error taxonomy."""

from __future__ import annotations

from enum import StrEnum


class NodeType(StrEnum):
    INPUT = "input"
    LLM = "llm"
    HTTP_REQUEST = "http_request"
    JSON_TRANSFORM = "json_transform"
    CONDITION = "condition"
    LOGIC = "logic"
    OUTPUT = "output"


class ExecutionStatus(StrEnum):
    """Lifecycle of a whole workflow run."""

    QUEUED = "QUEUED"
    RUNNING = "RUNNING"
    WAITING = "WAITING"
    COMPLETED = "COMPLETED"
    FAILED = "FAILED"
    CANCELLED = "CANCELLED"

    @property
    def is_terminal(self) -> bool:
        return self in {
            ExecutionStatus.COMPLETED,
            ExecutionStatus.FAILED,
            ExecutionStatus.CANCELLED,
        }


class NodeStatus(StrEnum):
    """Lifecycle of a single node inside a run."""

    QUEUED = "QUEUED"
    RUNNING = "RUNNING"
    WAITING = "WAITING"  # waiting on retry backoff
    COMPLETED = "COMPLETED"
    FAILED = "FAILED"
    CANCELLED = "CANCELLED"
    SKIPPED = "SKIPPED"  # branch not taken

    @property
    def is_terminal(self) -> bool:
        return self in {
            NodeStatus.COMPLETED,
            NodeStatus.FAILED,
            NodeStatus.CANCELLED,
            NodeStatus.SKIPPED,
        }


class ErrorCategory(StrEnum):
    """Coarse failure taxonomy used by the evaluation harness."""

    VALIDATION = "validation"
    TIMEOUT = "timeout"
    NETWORK = "network"
    PROVIDER = "provider"
    SECURITY = "security"
    CONFIGURATION = "configuration"
    TRANSFORM = "transform"
    CANCELLED = "cancelled"
    INTERNAL = "internal"


class ValidationSeverity(StrEnum):
    ERROR = "error"
    WARNING = "warning"
