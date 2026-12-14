"""JSON report, versioned by its `schema` field and described by report.schema.json."""

from __future__ import annotations

import json
from dataclasses import asdict
from importlib import resources
from pathlib import Path
from typing import Any

from mcp_testkit.model import BudgetRow, CheckResult, Finding, SuiteReport

SCHEMA_ID = "mcp-testkit/report/v1"


def report_to_dict(report: SuiteReport) -> dict[str, Any]:
    return {
        "schema": SCHEMA_ID,
        "tool": {"name": "mcp-testkit", "version": report.tool_version, "mcp_sdk": report.sdk_version},
        "started_at": report.started_at,
        "duration_s": report.duration_s,
        "target": report.target,
        "server": asdict(report.server),
        "connect_error": report.connect_error,
        "restarts": report.restarts,
        "summary": {
            "total": len(report.checks),
            "passed": report.counts()["pass"],
            "warned": report.counts()["warn"],
            "failed": report.counts()["fail"],
            "skipped": report.counts()["skip"],
            "errored": report.counts()["error"],
        },
        "settings": report.settings,
        "checks": [_check(result) for result in report.checks],
        "budgets": [_budget(row) for row in report.budgets],
    }


def _check(result: CheckResult) -> dict[str, Any]:
    return {
        "id": result.id,
        "category": result.category,
        "title": result.title,
        "status": result.status.value,
        "summary": result.summary,
        "duration_s": result.duration_s,
        "metrics": result.metrics,
        "findings": [_finding(f) for f in result.findings],
    }


def _finding(finding: Finding) -> dict[str, Any]:
    return {
        "severity": finding.severity.value,
        "subject": finding.subject,
        "message": finding.message,
        "details": finding.details,
    }


def _budget(row: BudgetRow) -> dict[str, Any]:
    return {
        "tool": row.tool,
        "samples": row.samples,
        "planned": row.planned,
        "p50_ms": _round(row.p50_ms),
        "p95_ms": _round(row.p95_ms),
        "max_ms": _round(row.max_ms),
        "errors": row.errors,
        "error_rate": row.error_rate,
        "budget": {
            "p50_ms": row.p50_budget_ms,
            "p95_ms": row.p95_budget_ms,
            "max_error_rate": row.max_error_rate,
        },
        "latency_status": row.latency_status.value,
        "error_status": row.error_status.value,
        "status": row.status.value,
        "stopped_early": row.stopped_early,
        "last_error": row.last_error,
    }


def _round(value: float | None) -> float | None:
    return round(value, 3) if value is not None else None


def write_json(report: SuiteReport, path: str | Path) -> None:
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(
        json.dumps(report_to_dict(report), indent=2, ensure_ascii=False) + "\n", encoding="utf-8"
    )


def load_report_schema() -> dict[str, Any]:
    """The JSON Schema every JSON report validates against."""
    text = resources.files("mcp_testkit").joinpath("report.schema.json").read_text(encoding="utf-8")
    schema: dict[str, Any] = json.loads(text)
    return schema
