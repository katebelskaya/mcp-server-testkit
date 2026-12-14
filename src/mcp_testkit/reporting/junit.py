"""JUnit XML: one testcase per check, readable by CI test reporters."""

from __future__ import annotations

import xml.etree.ElementTree as ET
from pathlib import Path

from mcp_testkit.model import CheckResult, Status, SuiteReport


def render_junit(report: SuiteReport) -> str:
    counts = report.counts()
    name = f"mcp-testkit: {report.server.name or 'server'}"
    attributes = {
        "name": name,
        "tests": str(len(report.checks)),
        "failures": str(counts["fail"]),
        "errors": str(counts["error"]),
        "skipped": str(counts["skip"]),
        "time": f"{report.duration_s:.3f}",
    }
    suites = ET.Element("testsuites", attributes)
    suite = ET.SubElement(suites, "testsuite", {**attributes, "timestamp": report.started_at})
    properties = ET.SubElement(suite, "properties")
    for key, value in [
        ("server.name", report.server.name),
        ("server.version", report.server.version),
        ("protocol.version", report.server.protocol_version),
        ("transport", report.target.get("transport")),
        ("mcp_testkit.version", report.tool_version),
        ("mcp_sdk.version", report.sdk_version),
        ("restarts", str(report.restarts)),
    ]:
        ET.SubElement(properties, "property", {"name": key, "value": value or ""})
    for result in report.checks:
        _testcase(suite, result)
    ET.indent(suites)
    return ET.tostring(suites, encoding="unicode", xml_declaration=True) + "\n"


def _testcase(suite: ET.Element, result: CheckResult) -> None:
    case = ET.SubElement(
        suite,
        "testcase",
        {
            "classname": f"mcp_testkit.{result.category}",
            "name": result.id,
            "time": f"{result.duration_s:.3f}",
        },
    )
    body = "\n".join(f.line() for f in result.findings)
    if result.status is Status.FAIL:
        ET.SubElement(case, "failure", {"message": result.summary, "type": "fail"}).text = body
    elif result.status is Status.ERROR:
        ET.SubElement(case, "error", {"message": result.summary, "type": "error"}).text = body
    elif result.status is Status.SKIP:
        ET.SubElement(case, "skipped", {"message": result.summary})
    elif body:
        ET.SubElement(case, "system-out").text = f"{result.status.label}: {result.summary}\n{body}"


def write_junit(report: SuiteReport, path: str | Path) -> None:
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(render_junit(report), encoding="utf-8")
