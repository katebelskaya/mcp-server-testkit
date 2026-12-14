"""AT-1 and AT-2: every check passes the good server and flags the flawed one (SPEC.md section 7)."""

from __future__ import annotations

import pytest

from mcp_testkit import Status, SuiteReport
from mcp_testkit.checks import registry

pytestmark = pytest.mark.acceptance

CHECK_IDS = [spec.id for spec in registry()]

# One row per planted flaw (SPEC.md section 6): each check must fail for the reason it was built for,
# with a finding that names it, not by accident.
PLANTED_FLAWS: dict[str, tuple[str, str]] = {
    "protocol.initialize": ("server", "completions"),
    "protocol.tools": ("tool:word_stats", "outputschema"),
    "protocol.resources": ("resource:notes://archive", "cannot be read"),
    "protocol.prompts": ("prompt:summarize_notes", "subject"),
    "protocol.unknown-tool": ("server", "succeeded"),
    "protocol.timeout": ("tool:slow_report", "ping"),
    "protocol.stdout-hygiene": ("server", "quick-notes 0.3 ready"),
    "schema.json-schema": ("tool:search", "minimum"),
    "schema.required": ("tool:save_note", "tags"),
    "schema.descriptions": ("tool:word_stats", "no description"),
    "schema.naming": ("tool:Fetch Report", "sep-986"),
    "schema.duplicates": ("tool:search", "listed 2 times"),
    "robustness.malformed-args": ("tool:save_note", "crash"),
    "robustness.missing-args": ("tool:save_note", "crash"),
    "robustness.oversized": ("tool:save_note", "crash"),
    "robustness.unicode": ("tool:save_note", "crash"),
    "robustness.null-bytes": ("tool:save_note", "crash"),
    "budgets.latency": ("tool:slow_report", "p95"),
    "budgets.error-rate": ("tool:word_stats", "error rate"),
}


def test_registry_matches_the_spec() -> None:
    assert len(CHECK_IDS) == 19
    assert len(set(CHECK_IDS)) == 19
    assert sorted(CHECK_IDS) == sorted(PLANTED_FLAWS)
    categories = {check_id.split(".")[0] for check_id in CHECK_IDS}
    assert categories == {"protocol", "schema", "robustness", "budgets"}


@pytest.mark.parametrize("check_id", CHECK_IDS)
def test_good_server_passes(good_report: SuiteReport, check_id: str) -> None:
    result = good_report.result(check_id)
    assert result.status is Status.PASS, result.describe()


@pytest.mark.parametrize("check_id", CHECK_IDS)
def test_flawed_server_is_flagged(flawed_report: SuiteReport, check_id: str) -> None:
    result = flawed_report.result(check_id)
    assert result.status is Status.FAIL, result.describe()


@pytest.mark.parametrize(("check_id", "subject", "needle"), [(k, *v) for k, v in PLANTED_FLAWS.items()])
def test_findings_name_the_planted_flaw(
    flawed_report: SuiteReport, check_id: str, subject: str, needle: str
) -> None:
    result = flawed_report.result(check_id)
    failing = [f for f in result.findings if f.severity is Status.FAIL]
    assert any(f.subject == subject and needle in f.message.lower() for f in failing), result.describe()


def test_good_server_identity_and_run_facts(good_report: SuiteReport) -> None:
    assert good_report.server.name == "recipe-box"
    assert good_report.server.protocol_version == "2025-11-25"
    assert good_report.restarts == 0
    budget_tools = {row.tool for row in good_report.budgets}
    assert budget_tools == {"search_recipes", "scale_recipe", "convert_units", "check_pantry"}
    assert all(row.status is Status.PASS for row in good_report.budgets)


def test_destructive_tool_is_never_called(good_report: SuiteReport) -> None:
    findings = good_report.result("protocol.tools").findings
    assert any(f.subject == "tool:delete_recipe" and "destructive" in f.message for f in findings)
    assert all(row.tool != "delete_recipe" for row in good_report.budgets)


def test_flawed_server_crashes_are_survived(flawed_report: SuiteReport) -> None:
    # one crash per robustness check, each followed by a restart
    assert flawed_report.restarts >= 5
    initialize = flawed_report.result("protocol.initialize")
    assert any(f.severity is Status.WARN and "version" in f.message for f in initialize.findings)


def test_slow_and_broken_tools_have_budget_rows(flawed_report: SuiteReport) -> None:
    rows = {row.tool: row for row in flawed_report.budgets}
    assert rows["slow_report"].status is Status.FAIL
    slow_p95 = rows["slow_report"].p95_ms
    assert slow_p95 is not None
    assert slow_p95 > 1000
    assert rows["word_stats"].error_rate == 1.0
    assert rows["save_note"].status is Status.PASS
