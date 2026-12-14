"""AT-4: the pytest plugin turns each check into one test item (SPEC.md section 4.4)."""

from __future__ import annotations

import pytest

from helpers import DEMO_CONFIG, FLAWED_SERVER, GOOD_SERVER, server_command_line

pytest_plugins = ["pytester"]
pytestmark = pytest.mark.acceptance

TEST_FILE = """
def test_mcp_server(mcp_check):
    mcp_check.assert_ok()
"""


def test_every_selected_check_is_a_passing_item(pytester: pytest.Pytester) -> None:
    pytester.makepyfile(TEST_FILE)
    result = pytester.runpytest(
        f"--mcp-server={server_command_line(GOOD_SERVER)}",
        f"--mcp-config={DEMO_CONFIG}",
        "--mcp-checks=protocol.*,schema.*",
        "-v",
    )
    result.assert_outcomes(passed=12)
    result.stdout.fnmatch_lines(["*test_mcp_server?protocol.initialize? PASSED*"])


def test_flawed_server_fails_its_items(pytester: pytest.Pytester) -> None:
    pytester.makepyfile(TEST_FILE)
    result = pytester.runpytest(
        f"--mcp-server={server_command_line(FLAWED_SERVER)}",
        f"--mcp-config={DEMO_CONFIG}",
        "--mcp-checks=schema.*",
    )
    result.assert_outcomes(failed=5)
    result.stdout.fnmatch_lines(["*Fetch Report*"])


def test_ini_options_configure_the_server(pytester: pytest.Pytester) -> None:
    pytester.makeini(
        f"[pytest]\nmcp_server = {server_command_line(GOOD_SERVER)}\nmcp_config = {DEMO_CONFIG}\n"
        "mcp_checks = schema.*\n"
    )
    pytester.makepyfile(TEST_FILE)
    result = pytester.runpytest()
    result.assert_outcomes(passed=5)


def test_report_fixture_is_available(pytester: pytest.Pytester) -> None:
    pytester.makepyfile(
        """
        def test_report(mcp_report):
            assert mcp_report.server.name == "recipe-box"
            assert {r.id for r in mcp_report.checks} == {"schema.naming", "schema.duplicates"}
        """
    )
    result = pytester.runpytest(
        f"--mcp-server={server_command_line(GOOD_SERVER)}", "--mcp-checks=schema.naming,schema.duplicates"
    )
    result.assert_outcomes(passed=1)
