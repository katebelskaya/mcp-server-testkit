"""Report writers: console text, JSON (with its JSON Schema), Markdown and JUnit XML."""

from mcp_testkit.reporting.console import render_console, render_result_line
from mcp_testkit.reporting.json_report import load_report_schema, report_to_dict, write_json
from mcp_testkit.reporting.junit import render_junit, write_junit
from mcp_testkit.reporting.markdown import render_markdown, write_markdown

__all__ = [
    "load_report_schema",
    "render_console",
    "render_junit",
    "render_markdown",
    "render_result_line",
    "report_to_dict",
    "write_json",
    "write_junit",
    "write_markdown",
]
