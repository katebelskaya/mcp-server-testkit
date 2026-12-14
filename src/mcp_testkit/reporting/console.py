"""Plain-text report for a terminal or a CI log, with optional ANSI color."""

from __future__ import annotations

from mcp_testkit.model import BudgetRow, CheckResult, Status, SuiteReport

COLOURS = {
    Status.PASS: "\033[32m",
    Status.INFO: "\033[32m",
    Status.WARN: "\033[33m",
    Status.FAIL: "\033[31m",
    Status.ERROR: "\033[35m",
    Status.SKIP: "\033[2m",
}
RESET = "\033[0m"
TOP_FINDINGS = 3


def _status(status: Status, color: bool) -> str:
    label = f"{status.label:<5}"
    return f"{COLOURS[status]}{label}{RESET}" if color else label


def render_result_line(result: CheckResult, *, color: bool = False, width: int = 110) -> str:
    """One line per check: id, status, summary."""
    summary = result.summary
    room = max(width - 36, 20)
    if len(summary) > room:
        summary = summary[: room - 3] + "..."
    return f"{result.id:<27} {_status(result.status, color)} {summary}"


def render_console(
    report: SuiteReport, *, color: bool = False, verbose: bool = True, header: bool = True
) -> str:
    lines: list[str] = []
    if header:
        lines.append(_header(report))
        lines.append("")
        lines.extend(render_result_line(result, color=color) for result in report.checks)
    if verbose:
        details = [result for result in report.checks if result.problems() or result.status is Status.ERROR]
        if details:
            lines.append("")
            lines.append("Findings")
            for result in details:
                problems = result.problems() or [f for f in result.findings if f.severity is Status.ERROR]
                lines.append(f"  {result.id}")
                for finding in problems[:TOP_FINDINGS]:
                    lines.append(
                        f"    {_status(finding.severity, color)} {finding.subject}: {finding.message}"
                    )
                if len(problems) > TOP_FINDINGS:
                    lines.append(f"    ... {len(problems) - TOP_FINDINGS} more in the JSON report")
        if report.budgets:
            lines.append("")
            lines.append("Budgets")
            lines.extend(_budget_lines(report.budgets, color))
    lines.append("")
    lines.append(totals_line(report))
    return "\n".join(lines)


def _header(report: SuiteReport) -> str:
    server = report.server
    if report.connect_error is not None:
        who = "server not reached"
    else:
        who = f"server {server.name} {server.version or '(no version)'}, protocol {server.protocol_version}"
    target = report.target.get("url") or " ".join(report.target.get("command", []))
    transport = report.target["transport"]
    return f"mcp-testkit {report.tool_version} (mcp SDK {report.sdk_version}) | {who} | {transport}: {target}"


def _budget_lines(rows: list[BudgetRow], color: bool) -> list[str]:
    lines = [f"  {'tool':<22} {'calls':>5} {'p50 ms':>8} {'p95 ms':>8} {'errors':>7}  verdict"]
    for row in rows:
        p50 = f"{row.p50_ms:.1f}" if row.p50_ms is not None else "-"
        p95 = f"{row.p95_ms:.1f}" if row.p95_ms is not None else "-"
        lines.append(
            f"  {row.tool[:22]:<22} {row.samples:>5} {p50:>8} {p95:>8} {row.error_rate:>7.0%}  "
            f"{_status(row.status, color)}"
        )
    return lines


def totals_line(report: SuiteReport) -> str:
    counts = report.counts()
    parts = [f"{counts[key]} {name}" for key, name in _TOTAL_NAMES if counts[key] or key in ("pass", "fail")]
    text = f"{len(report.checks)} checks: {', '.join(parts)} in {report.duration_s:.1f} s"
    if report.restarts:
        text += f"; the server was restarted {report.restarts} times after crashes"
    if report.connect_error is not None:
        text += f"\ncould not test the server: {report.connect_error}"
    return text


_TOTAL_NAMES = [
    ("pass", "passed"),
    ("warn", "warned"),
    ("fail", "failed"),
    ("skip", "skipped"),
    ("error", "errored"),
]
