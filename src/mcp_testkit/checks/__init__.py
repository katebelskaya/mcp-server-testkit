"""The checks. Importing this package registers all of them."""

from mcp_testkit.checks import budgets, protocol, robustness, schema_lint
from mcp_testkit.checks.base import (
    CATEGORIES,
    CheckContext,
    CheckSpec,
    Recorder,
    UnknownCheck,
    check,
    registry,
    select,
)

__all__ = [
    "CATEGORIES",
    "CheckContext",
    "CheckSpec",
    "Recorder",
    "UnknownCheck",
    "budgets",
    "check",
    "protocol",
    "registry",
    "robustness",
    "schema_lint",
    "select",
]
