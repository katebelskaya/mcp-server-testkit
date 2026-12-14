from __future__ import annotations

import pytest

from helpers import DEMO_CONFIG, FLAWED_SERVER, GOOD_SERVER, server_command
from mcp_testkit import Config, StdioTarget, SuiteReport, load_config, run_suite_sync


@pytest.fixture(scope="session")
def demo_config() -> Config:
    return load_config(DEMO_CONFIG)


@pytest.fixture(scope="session")
def good_report(demo_config: Config) -> SuiteReport:
    return run_suite_sync(StdioTarget(command=server_command(GOOD_SERVER)), demo_config)


@pytest.fixture(scope="session")
def flawed_report(demo_config: Config) -> SuiteReport:
    return run_suite_sync(StdioTarget(command=server_command(FLAWED_SERVER)), demo_config)
