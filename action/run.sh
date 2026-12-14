#!/usr/bin/env bash
# The composite action's steps live in this script, not inline in action.yml, so the same steps can run on
# a laptop (scripts/action_smoke.py). Inputs arrive as INPUT_* environment variables and are never expanded
# into the script text, so a crafted input cannot inject shell code. MCP_TESTKIT_BIN skips the install
# when a CLI is already present, which keeps the acceptance tests fast.
set -euo pipefail

report_dir="${INPUT_REPORT_DIR:-mcp-testkit-report}"
mkdir -p "$report_dir"

if [ -n "${INPUT_COMMAND:-}" ] && [ -n "${INPUT_URL:-}" ]; then
  echo "::error::mcp-server-testkit: set either 'command' or 'url', not both"
  exit 2
fi

if [ -n "${MCP_TESTKIT_BIN:-}" ]; then
  testkit="$MCP_TESTKIT_BIN"
else
  venv="${RUNNER_TEMP:-${TMPDIR:-/tmp}}/mcp-testkit-venv"
  "${INPUT_PYTHON:-python3}" -m venv "$venv"
  "$venv/bin/python" -m pip install --quiet --disable-pip-version-check "${GITHUB_ACTION_PATH:?GITHUB_ACTION_PATH is not set}"
  testkit="$venv/bin/mcp-testkit"
fi

args=(run --no-color
  --json "$report_dir/report.json"
  --markdown "$report_dir/report.md"
  --junit "$report_dir/junit.xml"
  --fail-on "${INPUT_FAIL_ON:-fail}")
if [ -n "${INPUT_CONFIG:-}" ]; then args+=(--config "$INPUT_CONFIG"); fi
if [ -n "${INPUT_CHECKS:-}" ]; then args+=(--checks "$INPUT_CHECKS"); fi
if [ -n "${INPUT_COMMAND:-}" ]; then args+=(--stdio "$INPUT_COMMAND"); fi
if [ -n "${INPUT_URL:-}" ]; then args+=(--url "$INPUT_URL"); fi

set +e
"$testkit" "${args[@]}"
code=$?
set -e

if [ -f "$report_dir/report.md" ] && [ -n "${GITHUB_STEP_SUMMARY:-}" ]; then
  cat "$report_dir/report.md" >> "$GITHUB_STEP_SUMMARY"
fi
if [ -n "${GITHUB_OUTPUT:-}" ]; then
  if [ "$code" -eq 0 ]; then status=pass; else status=fail; fi
  {
    echo "status=$status"
    echo "report-dir=$report_dir"
  } >> "$GITHUB_OUTPUT"
fi
exit "$code"
