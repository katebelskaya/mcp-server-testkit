from __future__ import annotations

import json
import xml.etree.ElementTree as ET
from pathlib import Path

import jsonschema
import pytest

from mcp_testkit.model import BudgetRow, CheckResult, Finding, ServerIdentity, Status, SuiteReport
from mcp_testkit.reporting import (
    load_report_schema,
    render_console,
    render_junit,
    render_markdown,
    report_to_dict,
    write_json,
)


def result(check_id: str, status: Status, summary: str, *findings: Finding) -> CheckResult:
    return CheckResult(check_id, check_id.split(".")[0], check_id, status, summary, list(findings), {}, 0.25)


def sample(*, failing: bool = True, connect_error: str | None = None) -> SuiteReport:
    checks = [
        result("protocol.tools", Status.PASS, "2 tools listed", Finding(Status.INFO, "tool:a", "answered")),
        result(
            "schema.descriptions",
            Status.WARN,
            "tool:a: parameters without a description: q",
            Finding(Status.WARN, "tool:a", "parameters without a description: q"),
        ),
        result("protocol.resources", Status.SKIP, "the server does not advertise resources"),
    ]
    if failing:
        checks.append(
            result(
                "schema.naming",
                Status.FAIL,
                "tool:Bad|Name: breaks SEP-986",
                Finding(Status.FAIL, "tool:Bad|Name", "the name 'Bad|Name' breaks SEP-986: it contains '|'"),
            )
        )
    budgets = [
        BudgetRow(
            tool="a",
            samples=20,
            planned=20,
            p50_ms=1.5,
            p95_ms=3.25,
            max_ms=4.0,
            errors=0,
            error_rate=0.0,
            p50_budget_ms=250.0,
            p95_budget_ms=1000.0,
            max_error_rate=0.05,
            latency_status=Status.PASS,
            error_status=Status.PASS,
        )
    ]
    return SuiteReport(
        tool_version="0.1.0",
        sdk_version="2.3.0",
        started_at="2026-12-12T10:00:00+00:00",
        duration_s=1.5,
        target={"transport": "stdio", "command": ["python", "server.py"]},
        server=ServerIdentity(
            name="unit", version="1.0", protocol_version="2025-11-25", capabilities={"tools": {}}
        ),
        checks=checks,
        budgets=budgets,
        connect_error=connect_error,
    )


def test_json_report_validates_against_its_schema(tmp_path: Path) -> None:
    path = tmp_path / "out" / "report.json"
    write_json(sample(), path)
    data = json.loads(path.read_text())
    jsonschema.validate(data, load_report_schema())
    assert data["summary"] == {"total": 4, "passed": 1, "warned": 1, "failed": 1, "skipped": 1, "errored": 0}
    assert data["budgets"][0]["p95_ms"] == 3.25


def test_json_report_of_an_unreachable_server_validates() -> None:
    jsonschema.validate(report_to_dict(sample(connect_error="could not start")), load_report_schema())


def test_junit_has_one_testcase_per_check() -> None:
    root = ET.fromstring(render_junit(sample()))
    suite = root.find("testsuite")
    assert suite is not None
    assert suite.get("tests") == "4"
    assert suite.get("failures") == "1"
    assert suite.get("skipped") == "1"
    cases = {case.get("name"): case for case in suite.findall("testcase")}
    assert set(cases) == {"protocol.tools", "schema.descriptions", "protocol.resources", "schema.naming"}
    assert cases["schema.naming"].find("failure") is not None
    assert cases["protocol.resources"].find("skipped") is not None
    warn_out = cases["schema.descriptions"].find("system-out")
    assert warn_out is not None
    assert warn_out.text is not None
    assert warn_out.text.startswith("WARN")


def test_markdown_escapes_pipes_and_lists_findings() -> None:
    markdown = render_markdown(sample())
    assert "| Check | Status | Summary |" in markdown
    assert "| `schema.naming` | FAIL | tool:Bad\\|Name: breaks SEP-986 |" in markdown
    assert "### Budgets" in markdown
    assert "<details><summary><code>schema.naming</code>: 1 finding(s)</summary>" in markdown


def test_console_report() -> None:
    text = render_console(sample())
    assert text.splitlines()[-1] == "4 checks: 1 passed, 1 warned, 1 failed, 1 skipped in 1.5 s"
    assert "schema.naming" in text
    assert "\033[" not in text
    assert "\033[31m" in render_console(sample(), color=True)


@pytest.mark.parametrize(
    ("failing", "connect_error", "fail_on", "code"),
    [
        (True, None, "fail", 1),
        (False, None, "fail", 0),
        (False, None, "warn", 1),
        (False, "could not start", "fail", 2),
    ],
)
def test_exit_codes(failing: bool, connect_error: str | None, fail_on: str, code: int) -> None:
    assert sample(failing=failing, connect_error=connect_error).exit_code(fail_on) == code
