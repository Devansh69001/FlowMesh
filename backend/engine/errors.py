"""Engine error hierarchy.

Every engine error carries an :class:`ErrorCategory` so the evaluation
harness can aggregate failures without string-matching messages.
"""

from __future__ import annotations

from backend.enums import ErrorCategory


class FlowMeshError(Exception):
    """Base class for all engine errors."""

    category: ErrorCategory = ErrorCategory.INTERNAL
    retryable: bool = False

    def __init__(self, message: str, *, details: dict | None = None) -> None:
        super().__init__(message)
        self.message = message
        self.details = details or {}

    def to_dict(self) -> dict:
        return {
            "message": self.message,
            "category": str(self.category),
            "retryable": self.retryable,
            "details": self.details,
        }


class WorkflowValidationError(FlowMeshError):
    category = ErrorCategory.VALIDATION


class NodeConfigurationError(FlowMeshError):
    category = ErrorCategory.CONFIGURATION


class NodeExecutionError(FlowMeshError):
    """Generic runtime failure inside a node."""

    category = ErrorCategory.INTERNAL
    retryable = True


class NodeTimeoutError(FlowMeshError):
    category = ErrorCategory.TIMEOUT
    retryable = True


class NetworkError(FlowMeshError):
    category = ErrorCategory.NETWORK
    retryable = True


class ProviderError(FlowMeshError):
    category = ErrorCategory.PROVIDER
    retryable = True


class SecurityError(FlowMeshError):
    """Raised when a node attempts a disallowed operation. Never retried."""

    category = ErrorCategory.SECURITY
    retryable = False


class TransformError(FlowMeshError):
    category = ErrorCategory.TRANSFORM
    retryable = False


class ExecutionCancelled(FlowMeshError):
    category = ErrorCategory.CANCELLED
    retryable = False
