"""IOIF runtime error hierarchy."""

from __future__ import annotations


class IOIFError(Exception):
    """Base error for all IOIF runtime failures."""


class InvalidTransitionError(IOIFError):
    """Raised when an FSM transition violates the mode's transition table."""


class InvariantViolationError(IOIFError):
    """Raised when an operation violates a hard IOIF invariant (I1-I5)."""


class SandboxViolationError(InvariantViolationError):
    """Raised when a path resolves outside the configured sandbox root (I3)."""


class RetryExhaustedError(InvariantViolationError):
    """Raised when an action node or verification loop exceeds its retry bound (I4)."""


class DAGValidationError(IOIFError):
    """Raised when an action DAG contains cycles, duplicates, or dangling dependencies."""


class SchemaValidationError(IOIFError):
    """Raised when a runtime snapshot fails validation against ioif_state.schema.json."""
