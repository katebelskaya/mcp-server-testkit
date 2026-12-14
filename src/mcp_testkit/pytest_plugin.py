"""pytest plugin: every selected check becomes one test item (SPEC.md section 4.4).

Registered through the `pytest11` entry point and inert until a test asks for its fixtures:

    def test_mcp_server(mcp_check):
        mcp_check.assert_ok()

    pytest --mcp-server "python -m my_server"
"""

from __future__ import annotations

import shlex
from pathlib import Path

import pytest

from mcp_testkit.checks import UnknownCheck, select
from mcp_testkit.config import Config, find_config, load_config
from mcp_testkit.connection import HttpTarget, StdioTarget, Target
from mcp_testkit.model import CheckResult, SuiteReport
from mcp_testkit.runner import run_suite_sync

OPTIONS = {
    "mcp_server": "command that starts the MCP server over stdio",
    "mcp_url": "Streamable HTTP endpoint of a running MCP server",
    "mcp_config": "mcp-testkit TOML config file",
    "mcp_checks": "comma-separated check ids or globs (default: all)",
}


def pytest_addoption(parser: pytest.Parser) -> None:
    group = parser.getgroup("mcp-testkit")
    for name, help_text in OPTIONS.items():
        group.addoption(f"--{name.replace('_', '-')}", dest=name, default=None, help=help_text)
        parser.addini(name, help_text, default=None)


def _option(config: pytest.Config, name: str) -> str | None:
    value = config.getoption(name) or config.getini(name)
    return str(value) if value else None


def _patterns(config: pytest.Config) -> list[str] | None:
    raw = _option(config, "mcp_checks")
    return [p for p in raw.split(",") if p.strip()] if raw else None


def pytest_generate_tests(metafunc: pytest.Metafunc) -> None:
    if "mcp_check" not in metafunc.fixturenames:
        return
    patterns = _patterns(metafunc.config) or _settings(metafunc.config).run.checks
    try:
        specs = select(patterns)
    except UnknownCheck as exc:
        raise pytest.UsageError(f"mcp-testkit: {exc}") from exc
    ids = [spec.id for spec in specs]
    metafunc.parametrize("mcp_check", ids, ids=ids, indirect=True)


def _settings(config: pytest.Config) -> Config:
    path = _option(config, "mcp_config")
    if path:
        return load_config(path)
    found = find_config(Path(config.rootpath))
    return load_config(found) if found else Config()


@pytest.fixture(scope="session")
def mcp_testkit_config(pytestconfig: pytest.Config) -> Config:
    """The testkit settings: --mcp-config, else mcp-testkit.toml or [tool.mcp-testkit] in the rootdir."""
    return _settings(pytestconfig)


@pytest.fixture(scope="session")
def mcp_target(pytestconfig: pytest.Config, mcp_testkit_config: Config) -> Target:
    """The server under test. Override this fixture to build the target in code."""
    command = _option(pytestconfig, "mcp_server")
    url = _option(pytestconfig, "mcp_url")
    server = mcp_testkit_config.server
    if command:
        return StdioTarget(command=shlex.split(command), env=server.env, inherit_env=server.inherit_env)
    if url:
        return HttpTarget(url=url, headers=server.headers)
    if server.command:
        return StdioTarget(
            command=server.command, env=server.env, cwd=server.cwd, inherit_env=server.inherit_env
        )
    if server.url:
        return HttpTarget(url=server.url, headers=server.headers)
    raise pytest.UsageError(
        "mcp-testkit: no server configured; pass --mcp-server or --mcp-url, set mcp_server in the pytest ini "
        "options, or override the mcp_target fixture"
    )


@pytest.fixture(scope="session")
def mcp_report(pytestconfig: pytest.Config, mcp_target: Target, mcp_testkit_config: Config) -> SuiteReport:
    """The whole suite, run once per pytest session."""
    report = run_suite_sync(mcp_target, mcp_testkit_config, _patterns(pytestconfig))
    if report.connect_error is not None:
        pytest.fail(f"mcp-testkit could not test the server: {report.connect_error}", pytrace=False)
    return report


@pytest.fixture
def mcp_check(request: pytest.FixtureRequest, mcp_report: SuiteReport) -> CheckResult:
    """The result of one check; call `.assert_ok()` on it."""
    check_id: str = request.param
    return mcp_report.result(check_id)
