"""AT-7: the GitHub action's script writes the reports, the job summary and its outputs (SPEC.md section 4.5).

These runs reuse the installed CLI through MCP_TESTKIT_BIN; `make action-smoke` covers the install path.
"""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import pytest

from helpers import ACTION_SCRIPT, DEMO_CONFIG, FLAWED_SERVER, GOOD_SERVER, ROOT, server_command_line

pytestmark = pytest.mark.acceptance


def run_action(tmp_path: Path, server: Path, checks: str) -> subprocess.CompletedProcess[str]:
    env = os.environ | {
        "GITHUB_ACTION_PATH": str(ROOT),
        "GITHUB_STEP_SUMMARY": str(tmp_path / "summary.md"),
        "GITHUB_OUTPUT": str(tmp_path / "output.txt"),
        "RUNNER_TEMP": str(tmp_path / "runner"),
        "INPUT_COMMAND": server_command_line(server),
        "INPUT_URL": "",
        "INPUT_CONFIG": str(DEMO_CONFIG),
        "INPUT_CHECKS": checks,
        "INPUT_FAIL_ON": "fail",
        "INPUT_REPORT_DIR": str(tmp_path / "report"),
        "INPUT_PYTHON": sys.executable,
        "MCP_TESTKIT_BIN": str(Path(sys.executable).with_name("mcp-testkit")),
    }
    return subprocess.run(
        ["bash", str(ACTION_SCRIPT)], env=env, capture_output=True, text=True, timeout=300, check=False
    )


def test_good_server_passes_and_fills_the_job_summary(tmp_path: Path) -> None:
    proc = run_action(tmp_path, GOOD_SERVER, "protocol.*,schema.*")
    assert proc.returncode == 0, proc.stdout + proc.stderr
    for name in ("report.json", "report.md", "junit.xml"):
        assert (tmp_path / "report" / name).is_file()
    assert "| Check | Status |" in (tmp_path / "summary.md").read_text()
    outputs = (tmp_path / "output.txt").read_text().splitlines()
    assert "status=pass" in outputs
    assert f"report-dir={tmp_path / 'report'}" in outputs


def test_flawed_server_fails_the_step(tmp_path: Path) -> None:
    proc = run_action(tmp_path, FLAWED_SERVER, "schema.*")
    assert proc.returncode == 1, proc.stdout + proc.stderr
    assert "status=fail" in (tmp_path / "output.txt").read_text().splitlines()
    assert (tmp_path / "summary.md").read_text().count("FAIL") >= 5
