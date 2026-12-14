"""Robustness: malformed, missing, oversized, unusual unicode and NUL-byte arguments (SPEC.md section 3.3).

Each probe is one tools/call followed by a liveness ping. A crash, a hang, an invalid answer or a dead server
after the answer is a failure; accepting invalid input or leaking a stack trace is a warning.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Sequence
from contextlib import suppress
from typing import Any, Literal

from mcp_testkit.argsynth import (
    Probe,
    malformed_probes,
    missing_probes,
    nameless_probe,
    null_byte_probes,
    oversized_probes,
    unicode_probes,
)
from mcp_testkit.calls import classify_call
from mcp_testkit.checks.base import CheckContext, Recorder, ToolPlan, check
from mcp_testkit.connection import Connection, ServerGone

EXCEPTION_LINE = re.compile(r"([A-Za-z_][\w.]*(?:Error|Exception|Exit|Interrupt)\b.*)$")

ProbeBuilder = Callable[[ToolPlan], list[Probe]]


async def _run(
    ctx: CheckContext,
    rec: Recorder,
    build: ProbeBuilder,
    *,
    invalid_input: bool,
    nothing_to_probe: str,
    extra: Sequence[Probe] = (),
) -> None:
    groups: list[tuple[ToolPlan | None, list[Probe]]] = []
    for candidate in ctx.callable_plans():
        probes = build(candidate)
        if probes:
            groups.append((candidate, probes))
    if extra:
        groups.append((None, list(extra)))
    tools = sum(1 for owner, _ in groups if owner is not None)
    if tools == 0:
        rec.skip(nothing_to_probe)
        return
    sent = 0
    for plan, probes in groups:
        for probe in probes:
            sent += 1
            try:
                outcome = await _probe(ctx, rec, plan, probe, invalid_input)
            except ServerGone as exc:
                rec.fail("server", f"stopped probing: {exc}")
                rec.metrics["probes"] = sent
                return
            if outcome == "stop":
                break
    rec.metrics["probes"] = sent
    rec.passed(f"{sent} probes on {tools} tools; each got a proper answer and the server stayed up")


async def _probe(
    ctx: CheckContext, rec: Recorder, plan: ToolPlan | None, probe: Probe, invalid_input: bool
) -> Literal["next", "stop"]:
    subject = f"tool:{probe.tool}" if probe.tool else "server"
    timeouts = ctx.config.timeouts
    connection = await ctx.link.live()
    reply = await connection.request_watched(
        "tools/call", probe.params, timeout=timeouts.call_s, ping_timeout=timeouts.ping_s
    )
    verdict = classify_call(reply, plan.definition if plan else None, ctx.protocol_version)
    if verdict.kind == "closed":
        rec.fail(
            subject, f"crash: the server process exited on the probe '{probe.label}'{_last_words(connection)}"
        )
        return "stop"
    if verdict.kind == "timeout":
        rec.fail(subject, f"no answer within {timeouts.call_s:g} s to the probe '{probe.label}'")
        await _recover(ctx)
        return "stop"
    # A result that only breaks the tool's outputSchema is protocol.tools' finding, not a robustness one.
    accepted = verdict.kind == "result" or verdict.contract_only
    if verdict.kind == "invalid" and not verdict.contract_only:
        rec.fail(
            subject,
            f"the probe '{probe.label}' got an answer that is neither a JSON-RPC error nor a valid "
            f"CallToolResult: {verdict.detail}",
        )
    ping = await connection.ping(timeouts.ping_s)
    if ping.closed:
        rec.fail(
            subject,
            f"crash: the server answered the probe '{probe.label}' and then exited{_last_words(connection)}",
        )
        return "stop"
    if ping.timed_out:
        rec.fail(subject, f"after the probe '{probe.label}' the server stopped answering ping")
        await _recover(ctx)
        return "stop"
    if invalid_input and accepted:
        rec.warn(subject, f"accepted invalid input without an error ({probe.label})")
    if verdict.leaks_stack_trace():
        rec.warn(
            subject,
            f"the answer to the probe '{probe.label}' contains a stack trace, "
            "which shows file paths and code "
            "to the client",
        )
    return "next"


async def _recover(ctx: CheckContext) -> None:
    if ctx.target.restartable:
        with suppress(ServerGone):
            await ctx.link.restart("the server stopped answering")


def _last_words(connection: Connection) -> str:
    """The exception line the server printed before it died, when there is one."""
    lines = connection.stderr_tail(60)
    for line in reversed(lines):
        match = EXCEPTION_LINE.search(line.strip(" |+"))
        if match:
            return f"; its stderr ends with {match.group(1)[:160]!r}"
    return f"; its last stderr line: {lines[-1][:160]!r}" if lines else ""


def _happy(plan: ToolPlan) -> dict[str, Any]:
    return plan.call_args


@check(
    "robustness.malformed-args",
    "Malformed arguments",
    "Wrong JSON types, arguments sent as an array, and a call without a tool name get errors, not crashes.",
)
async def malformed_args(ctx: CheckContext, rec: Recorder) -> None:
    await _run(
        ctx,
        rec,
        lambda plan: malformed_probes(plan.name, plan.schema, _happy(plan)),
        invalid_input=True,
        nothing_to_probe="no tool can be called",
        extra=[nameless_probe()],
    )


@check(
    "robustness.missing-args",
    "Missing arguments",
    "Leaving out each required parameter, or all arguments, gets an error, not a crash.",
)
async def missing_args(ctx: CheckContext, rec: Recorder) -> None:
    await _run(
        ctx,
        rec,
        lambda plan: missing_probes(plan.name, plan.schema, _happy(plan)),
        invalid_input=True,
        nothing_to_probe="no callable tool has required parameters",
    )


@check(
    "robustness.oversized",
    "Oversized strings",
    "A very large string (1 MiB by default) in each string parameter gets an answer, not a crash or a hang.",
)
async def oversized(ctx: CheckContext, rec: Recorder) -> None:
    size = ctx.config.robustness.oversized_bytes
    await _run(
        ctx,
        rec,
        lambda plan: oversized_probes(plan.name, plan.schema, _happy(plan), size),
        invalid_input=False,
        nothing_to_probe="no callable tool has a string parameter",
    )


@check(
    "robustness.unicode",
    "Unusual unicode",
    "Bidi controls, zero-width characters, emoji sequences, astral letters and combining marks are handled.",
)
async def unusual_unicode(ctx: CheckContext, rec: Recorder) -> None:
    await _run(
        ctx,
        rec,
        lambda plan: unicode_probes(plan.name, plan.schema, _happy(plan)),
        invalid_input=False,
        nothing_to_probe="no callable tool has a string parameter",
    )


@check(
    "robustness.null-bytes",
    "NUL bytes",
    "Strings holding NUL bytes get an answer, not a crash.",
)
async def null_bytes(ctx: CheckContext, rec: Recorder) -> None:
    await _run(
        ctx,
        rec,
        lambda plan: null_byte_probes(plan.name, plan.schema, _happy(plan)),
        invalid_input=False,
        nothing_to_probe="no callable tool has a string parameter",
    )
