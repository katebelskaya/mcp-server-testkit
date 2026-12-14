"""Run the GitHub action's step script (action/run.sh) the way a runner would, install step included.

Points GITHUB_STEP_SUMMARY, GITHUB_OUTPUT and RUNNER_TEMP at a temporary directory, lets run.sh build its own
virtual environment and pip-install this repository into it, then checks the reports, the job summary and the
step outputs for both example servers. Needs network access to PyPI for that install.

    python scripts/action_smoke.py
"""

from __future__ import annotations

import os
import shlex
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def run_action(workdir: Path, server: str, checks: str) -> tuple[int, dict[str, str], str]:
    workdir.mkdir(parents=True, exist_ok=True)
    summary, outputs = workdir / "summary.md", workdir / "outputs.txt"
    env = {key: value for key, value in os.environ.items() if key != "MCP_TESTKIT_BIN"}
    env |= {
        "GITHUB_ACTION_PATH": str(ROOT),
        "GITHUB_STEP_SUMMARY": str(summary),
        "GITHUB_OUTPUT": str(outputs),
        "RUNNER_TEMP": str(workdir.parent / "runner-temp"),
        "INPUT_COMMAND": shlex.join([sys.executable, str(ROOT / "examples" / server / "server.py")]),
        "INPUT_URL": "",
        "INPUT_CONFIG": str(ROOT / "examples" / "mcp-testkit.toml"),
        "INPUT_CHECKS": checks,
        "INPUT_FAIL_ON": "fail",
        "INPUT_REPORT_DIR": str(workdir / "report"),
        "INPUT_PYTHON": sys.executable,
    }
    proc = subprocess.run(
        ["bash", str(ROOT / "action" / "run.sh")],
        env=env,
        cwd=ROOT,
        capture_output=True,
        text=True,
        timeout=900,
        check=False,
    )
    values = dict(line.split("=", 1) for line in outputs.read_text().splitlines() if "=" in line)
    for name in ("report.json", "report.md", "junit.xml"):
        if not (workdir / "report" / name).is_file():
            raise SystemExit(f"action smoke test: {name} was not written\n{proc.stdout}\n{proc.stderr}")
    if "| Check | Status |" not in summary.read_text():
        raise SystemExit("action smoke test: the job summary has no results table")
    return proc.returncode, values, proc.stdout + proc.stderr


def main() -> int:
    with tempfile.TemporaryDirectory(prefix="mcp-testkit-action-") as tmp:
        base = Path(tmp)
        code, outputs, log = run_action(base / "good", "good_server", "protocol.*,schema.*")
        if code != 0 or outputs.get("status") != "pass":
            print(log)
            print(f"action smoke test failed: good server exit {code}, outputs {outputs}")
            return 1
        code, outputs, log = run_action(base / "flawed", "flawed_server", "schema.*")
        if code != 1 or outputs.get("status") != "fail":
            print(log)
            print(f"action smoke test failed: flawed server exit {code}, outputs {outputs}")
            return 1
    print("action smoke test passed: installed from source, good server passed, flawed server failed")
    return 0


if __name__ == "__main__":
    sys.exit(main())
