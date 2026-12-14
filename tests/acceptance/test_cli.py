"""AT-3: the CLI's exit codes and report files (SPEC.md section 4.1)."""

from __future__ import annotations

import json
import sys
import xml.etree.ElementTree as ET
from pathlib import Path

import jsonschema
import pytest

from helpers import DEMO_CONFIG, FLAWED_SERVER, GOOD_SERVER, server_command, server_command_line
from mcp_testkit.checks import registry
from mcp_testkit.cli import main
from mcp_testkit.reporting import load_report_schema

pytestmark = pytest.mark.acceptance


def test_good_server_exits_0_and_writes_every_report(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    json_path, md_path, junit_path = tmp_path / "report.json", tmp_path / "report.md", tmp_path / "junit.xml"
    code = main(
        [
            "run",
            "--config",
            str(DEMO_CONFIG),
            "--json",
            str(json_path),
            "--markdown",
            str(md_path),
            "--junit",
            str(junit_path),
            "--no-color",
            "--",
            *server_command(GOOD_SERVER),
        ]
    )
    assert code == 0

    report = json.loads(json_path.read_text())
    jsonschema.validate(report, load_report_schema())
    assert report["summary"]["failed"] == 0
    assert len(report["checks"]) == 19
    assert report["server"]["name"] == "recipe-box"

    suite = ET.parse(junit_path).getroot()
    assert len(suite.findall(".//testcase")) == 19
    assert suite.findall(".//failure") == []

    markdown = md_path.read_text()
    assert "| Check | Status |" in markdown
    assert "budgets.latency" in markdown

    out = capsys.readouterr().out
    assert "protocol.initialize" in out
    assert "19 checks" in out


def test_flawed_server_exits_1(tmp_path: Path) -> None:
    junit_path = tmp_path / "junit.xml"
    code = main(
        [
            "run",
            "--config",
            str(DEMO_CONFIG),
            "--checks",
            "schema.*",
            "--junit",
            str(junit_path),
            "--quiet",
            "--stdio",
            server_command_line(FLAWED_SERVER),
        ]
    )
    assert code == 1
    suite = ET.parse(junit_path).getroot()
    assert len(suite.findall(".//testcase")) == 5
    assert len(suite.findall(".//failure")) == 5


def test_server_that_cannot_start_exits_2(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    code = main(["run", "--checks", "protocol.*", "--", str(tmp_path / "no-such-server")])
    assert code == 2
    assert "could not" in capsys.readouterr().out.lower()


@pytest.mark.parametrize(
    "argv",
    [
        ["run"],
        ["run", "--checks", "nope.*", "--", sys.executable, "-c", "pass"],
        ["run", "--stdio", "python server.py", "--url", "http://127.0.0.1:9/mcp"],
        ["run", "--fail-on", "sometimes", "--", sys.executable, "-c", "pass"],
    ],
    ids=["no-target", "unknown-check", "two-targets", "bad-fail-on"],
)
def test_usage_errors_exit_2(argv: list[str]) -> None:
    assert main(argv) == 2


def test_list_checks(capsys: pytest.CaptureFixture[str]) -> None:
    assert main(["list-checks"]) == 0
    out = capsys.readouterr().out
    assert all(spec.id in out for spec in registry())
