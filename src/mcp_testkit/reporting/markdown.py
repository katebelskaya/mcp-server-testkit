"""Markdown report, written for GitHub's job summary ($GITHUB_STEP_SUMMARY) and pull-request comments."""

from __future__ import annotations

from pathlib import Path

from mcp_testkit.model import Status, SuiteReport
from mcp_testkit.reporting.console import totals_line


def _cell(text: str) -> str:
    return text.replace("|", "\\|").replace("\n", " ")


def render_markdown(report: SuiteReport, *, title: str = "MCP server testkit report") -> str:
    server = report.server
    lines = [f"## {title}", ""]
    if report.connect_error is not None:
        lines += [f"**Could not test the server:** {_cell(report.connect_error)}", ""]
    else:
        lines += [
            f"Server **{_cell(server.name or '?')}** {_cell(server.version or '(no version)')}, "
            f"protocol `{server.protocol_version}`, transport `{report.target['transport']}`. "
            f"mcp-testkit {report.tool_version} on mcp SDK {report.sdk_version}.",
            "",
        ]
    lines += ["| Check | Status | Summary |", "|---|---|---|"]
    for result in report.checks:
        lines.append(f"| `{result.id}` | {result.status.label} | {_cell(result.summary)} |")
    lines += ["", totals_line(report).replace("\n", "  \n"), ""]
    if report.budgets:
        lines += [
            "### Budgets",
            "",
            "| Tool | Calls | p50 ms | p95 ms | Error rate | Verdict |",
            "|---|---:|---:|---:|---:|---|",
        ]
        for row in report.budgets:
            p50 = f"{row.p50_ms:.1f}" if row.p50_ms is not None else "-"
            p95 = f"{row.p95_ms:.1f}" if row.p95_ms is not None else "-"
            lines.append(
                f"| `{_cell(row.tool)}` | {row.samples} | {p50} | {p95} | {row.error_rate:.0%} "
                f"| {row.status.label} |"
            )
        lines.append("")
    problems = [result for result in report.checks if result.problems()]
    if problems:
        lines += ["### Findings", ""]
        for result in problems:
            found = result.problems()
            lines.append(f"<details><summary><code>{result.id}</code>: {len(found)} finding(s)</summary>")
            lines.append("")
            for finding in found:
                lines.append(
                    f"- **{finding.severity.label}** `{_cell(finding.subject)}`: {_cell(finding.message)}"
                )
            lines += ["", "</details>", ""]
    errored = [result for result in report.checks if result.status is Status.ERROR]
    if errored and report.connect_error is None:
        lines += ["### Checks that could not run", ""]
        lines += [f"- `{result.id}`: {_cell(result.summary)}" for result in errored]
        lines.append("")
    return "\n".join(lines)


def write_markdown(report: SuiteReport, path: str | Path) -> None:
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(render_markdown(report), encoding="utf-8")
