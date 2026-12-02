"""Exception hierarchy for the fiction runtime."""

from __future__ import annotations


class FictionError(Exception):
    """Base class for every fiction-specific error."""


class UnsupportedCapability(FictionError):
    """Raised when a platform or plugin does not support an operation."""


class ConfigurationError(FictionError):
    """Raised when configuration cannot be parsed or validated."""


class PluginError(FictionError):
    """Raised when a plugin fails to load or execute."""


class WorkflowError(FictionError):
    """Raised when a workflow cannot be completed."""


class SecurityError(FictionError):
    """Raised when a security policy is violated."""
