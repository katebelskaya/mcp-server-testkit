"""Runs the selected checks against one target and assembles the report."""

from __future__ import annotations

import logging
import time
import traceback
from collections.abc import Callable, Iterator, Sequence
from contextlib import contextmanager
from dataclasses import asdict
from datetime import UTC, datetime
from functools import partial
from importlib.metadata import PackageNotFoundError
from importlib.metadata import version as package_version

import anyio
from mcp import types

from mcp_testkit._version import __version__
from mcp_testkit.checks import CheckContext, CheckSpec, Recorder, select
from mcp_testkit.config import Config
from mcp_testkit.connection import ConnectError, ServerGone, ServerLink, Target, WireLog
from mcp_testkit.inventory import gather_inventory
from mcp_testkit.model import CheckResult, Finding, ServerIdentity, Status, SuiteReport

ResultCallback = Callable[[CheckResult], None]

# The SDK logs every unparsable stdout line and every failed tool call; the report already says it all.
_NOISY_LOGGERS = ("mcp", "client", "httpx", "httpx2", "httpcore", "httpcore2")


async def run_suite(
    target: Target,
    config: Config | None = None,
    checks: Sequence[str] | None = None,
    *,
    on_result: ResultCallback | None = None,
) -> SuiteReport:
    """Run the checks matching `checks` (glob patterns; default: the config's selection) against `target`."""
    config = config or Config()
    specs = select(list(checks) if checks is not None else config.run.checks)
    started_at = datetime.now(UTC).isoformat(timespec="seconds")
    started = time.perf_counter()
    wire = WireLog()
    results: dict[str, CheckResult] = {}
    server = ServerIdentity()
    connect_error: str | None = None
    budgets = []
    restarts = 0
    with _quiet_sdk_logs():
        async with anyio.create_task_group() as task_group:
            link = ServerLink(target, config, wire, task_group)
            try:
                if any(spec.id == "protocol.initialize" for spec in specs):
                    link.prepare_side_connection()  # opened now so its start-up overlaps the main one
                try:
                    connection = await link.connect()
                except ConnectError as exc:
                    connect_error = str(exc)
                else:
                    init = connection.init
                    if init is None:  # pragma: no cover - connect() always initializes
                        raise RuntimeError("the connection has no initialize result")
                    server = _identity(init)
                    inventory = await gather_inventory(
                        connection, server.capabilities, config.timeouts.call_s
                    )
                    context = CheckContext(config, target, link, init, inventory, wire)
                    for spec in sorted(specs, key=lambda s: s.runs_last):
                        result = await _run_check(spec, context)
                        results[spec.id] = result
                        if on_result is not None:
                            on_result(result)
                    budgets = context.cache.get("budgets", [])
            finally:
                restarts = link.restarts
                await link.close()
    if connect_error is not None:
        for spec in specs:
            results[spec.id] = _error_result(spec, f"could not test the server: {connect_error}")
            if on_result is not None:
                on_result(results[spec.id])
    return SuiteReport(
        tool_version=__version__,
        sdk_version=_sdk_version(),
        started_at=started_at,
        duration_s=round(time.perf_counter() - started, 3),
        target=target.describe(),
        server=server,
        checks=[results[spec.id] for spec in specs],
        budgets=list(budgets),
        restarts=restarts,
        connect_error=connect_error,
        settings={
            "timeouts": asdict(config.timeouts),
            "lint": asdict(config.lint),
            "robustness": asdict(config.robustness),
            "budgets": asdict(config.budgets.default),
            "allow_destructive": config.run.allow_destructive,
        },
    )


def run_suite_sync(
    target: Target,
    config: Config | None = None,
    checks: Sequence[str] | None = None,
    *,
    on_result: ResultCallback | None = None,
) -> SuiteReport:
    """`run_suite` for synchronous callers (the CLI, the pytest plugin, scripts)."""
    report: SuiteReport = anyio.run(partial(run_suite, target, config, checks, on_result=on_result))
    return report


async def _run_check(spec: CheckSpec, context: CheckContext) -> CheckResult:
    recorder = Recorder()
    started = time.perf_counter()
    try:
        await spec.func(context, recorder)
    except ServerGone as exc:
        return _error_result(
            spec, f"the server is gone: {exc}", recorder.findings, time.perf_counter() - started
        )
    except Exception as exc:
        details = "".join(traceback.format_exception(exc)[-6:])
        finding = Finding(Status.ERROR, "testkit", f"{type(exc).__name__}: {exc}", {"traceback": details})
        return CheckResult(
            id=spec.id,
            category=spec.category,
            title=spec.title,
            status=Status.ERROR,
            summary=f"the check itself failed: {type(exc).__name__}: {exc}",
            findings=[*recorder.findings, finding],
            duration_s=round(time.perf_counter() - started, 3),
        )
    return recorder.result(spec, round(time.perf_counter() - started, 3))


def _error_result(
    spec: CheckSpec, reason: str, findings: Sequence[Finding] = (), duration_s: float = 0.0
) -> CheckResult:
    return CheckResult(
        id=spec.id,
        category=spec.category,
        title=spec.title,
        status=Status.ERROR,
        summary=reason,
        findings=[*findings, Finding(Status.ERROR, "server", reason)],
        duration_s=round(duration_s, 3),
    )


def _identity(init: types.InitializeResult) -> ServerIdentity:
    info = init.server_info
    return ServerIdentity(
        name=info.name,
        version=info.version,
        title=info.title,
        protocol_version=init.protocol_version,
        capabilities=init.capabilities.model_dump(by_alias=True, mode="json", exclude_none=True),
        instructions=init.instructions,
    )


def _sdk_version() -> str:
    try:
        return package_version("mcp")
    except PackageNotFoundError:  # pragma: no cover
        return "unknown"


@contextmanager
def _quiet_sdk_logs() -> Iterator[None]:
    saved: dict[str, int] = {}
    for name in _NOISY_LOGGERS:
        logger = logging.getLogger(name)
        saved[name] = logger.level
        logger.setLevel(logging.CRITICAL + 1)
    try:
        yield
    finally:
        for name, level in saved.items():
            logging.getLogger(name).setLevel(level)
