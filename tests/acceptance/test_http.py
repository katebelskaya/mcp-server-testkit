"""AT-5: the suite runs over Streamable HTTP as well as stdio (SPEC.md section 1)."""

from __future__ import annotations

import subprocess
import sys
from collections.abc import Iterator

import pytest

from helpers import GOOD_SERVER, free_port, wait_for_port
from mcp_testkit import Config, HttpTarget, Status, run_suite_sync

pytestmark = pytest.mark.acceptance


@pytest.fixture(scope="module")
def good_server_url() -> Iterator[str]:
    port = free_port()
    process = subprocess.Popen(
        [sys.executable, str(GOOD_SERVER), "--http", "--port", str(port)],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    try:
        wait_for_port(port)
        yield f"http://127.0.0.1:{port}/mcp"
    finally:
        process.terminate()
        process.wait(timeout=15)


def test_every_check_passes_over_http(good_server_url: str, demo_config: Config) -> None:
    report = run_suite_sync(HttpTarget(url=good_server_url), demo_config)
    assert report.server.name == "recipe-box"
    assert report.target["transport"] == "http"
    for result in report.checks:
        expected = Status.SKIP if result.id == "protocol.stdout-hygiene" else Status.PASS
        assert result.status is expected, result.describe()


def test_unreachable_url_is_an_error_not_a_hang(demo_config: Config) -> None:
    report = run_suite_sync(HttpTarget(url=f"http://127.0.0.1:{free_port()}/mcp"), demo_config)
    assert report.connect_error is not None
    assert all(result.status is Status.ERROR for result in report.checks)
