"""Conformance, schema-lint, robustness and latency-budget tests for MCP servers."""

from mcp_testkit._version import __version__
from mcp_testkit.checks import registry, select
from mcp_testkit.config import Config, ConfigError, find_config, load_config
from mcp_testkit.connection import HttpTarget, StdioTarget, Target
from mcp_testkit.model import BudgetRow, CheckResult, Finding, ServerIdentity, Status, SuiteReport
from mcp_testkit.runner import run_suite, run_suite_sync

__all__ = [
    "BudgetRow",
    "CheckResult",
    "Config",
    "ConfigError",
    "Finding",
    "HttpTarget",
    "ServerIdentity",
    "Status",
    "StdioTarget",
    "SuiteReport",
    "Target",
    "__version__",
    "find_config",
    "load_config",
    "registry",
    "run_suite",
    "run_suite_sync",
    "select",
]
