"""Protocol checks: handshake, listings, calls, error paths and timeouts (SPEC.md section 3.1)."""

from __future__ import annotations

import base64
import binascii
from typing import Any

import anyio
from mcp import types
from mcp.shared.exceptions import MCPError

from mcp_testkit.calls import classify_call, wire_problem
from mcp_testkit.checks.base import CheckContext, Recorder, check
from mcp_testkit.connection import ConnectError, HttpTarget, Reply
from mcp_testkit.inventory import Listing
from mcp_testkit.schemas import as_list

MAX_READS = 20
CAPABILITY_LISTS = [("tools", "tools/list"), ("resources", "resources/list"), ("prompts", "prompts/list")]
ARGS_ORIGIN = {
    "config": "arguments from the config",
    "examples": "arguments from the schema's examples",
    "synthesized": "arguments built from the declared types",
}


@check(
    "protocol.initialize",
    "Initialize handshake and capabilities",
    "The handshake completes, serverInfo is filled in, and every advertised capability answers its method.",
)
async def initialize(ctx: CheckContext, rec: Recorder) -> None:
    init = ctx.init
    info = init.server_info
    caps = ctx.capabilities
    rec.metrics.update(protocol_version=init.protocol_version, capabilities=sorted(caps))
    rec.info(
        "server",
        f"negotiated protocol {init.protocol_version} with {info.name or '(no name)'} "
        f"{info.version or '(no version)'}",
    )
    if not (info.name or "").strip():
        rec.fail("server", "serverInfo.name is empty, so clients cannot tell which server answered")
    if not (info.version or "").strip():
        rec.warn("server", "serverInfo.version is empty, so clients and logs cannot tell releases apart")

    connection = await ctx.link.live()
    timeout = ctx.config.timeouts.call_s
    for capability, method in CAPABILITY_LISTS:
        reply = await connection.request(method, None, timeout=timeout)
        if capability in caps:
            _expect_served(rec, capability, method, reply)
        elif reply.ok:
            rec.warn(
                "server",
                f"answers {method} but does not advertise the {capability} capability, "
                "so clients will not ask for it",
            )
    if "logging" in caps:
        reply = await connection.request("logging/setLevel", {"level": "warning"}, timeout=timeout)
        _expect_served(rec, "logging", "logging/setLevel", reply)
    if "completions" in caps:
        reply = await connection.request("completion/complete", _completion_params(ctx), timeout=timeout)
        _expect_served(rec, "completions", "completion/complete", reply)

    ping = await connection.request("ping", None, timeout=timeout)
    if not ping.ok:
        rec.fail("server", f"ping got {ping.short()}")
    await _probe_discover(ctx, rec)
    rec.passed(f"protocol {init.protocol_version}; capabilities: {', '.join(sorted(caps)) or 'none'}")


def _expect_served(rec: Recorder, capability: str, method: str, reply: Reply) -> None:
    if reply.code == types.METHOD_NOT_FOUND:
        rec.fail(
            "server",
            f"advertises the {capability} capability, but {method} answers {reply.code} Method not found",
        )
    elif reply.closed or reply.timed_out:
        rec.fail("server", f"advertises the {capability} capability, but {method} got {reply.short()}")


def _completion_params(ctx: CheckContext) -> dict[str, Any]:
    prompts = ctx.inventory.prompts.objects() if ctx.inventory.prompts else []
    for prompt in prompts:
        arguments = prompt.get("arguments")
        for argument in arguments if isinstance(arguments, list) else []:
            if isinstance(argument, dict) and isinstance(argument.get("name"), str):
                return {
                    "ref": {"type": "ref/prompt", "name": prompt.get("name")},
                    "argument": {"name": argument["name"], "value": ""},
                }
    templates = ctx.inventory.templates.objects() if ctx.inventory.templates else []
    for template in templates:
        uri_template = template.get("uriTemplate")
        if isinstance(uri_template, str) and "{" in uri_template and "}" in uri_template:
            variable = uri_template.split("{", 1)[1].split("}", 1)[0].lstrip("+#./;?&").split(",")[0]
            return {
                "ref": {"type": "ref/resource", "uri": uri_template},
                "argument": {"name": variable, "value": ""},
            }
    return {
        "ref": {"type": "ref/prompt", "name": "mcp-testkit-probe"},
        "argument": {"name": "value", "value": ""},
    }


async def _probe_discover(ctx: CheckContext, rec: Recorder) -> None:
    """Report whether a fresh connection also speaks the 2026-07-28 stateless revision (info only)."""
    try:
        side = await ctx.link.take_side_connection()
    except ConnectError as exc:
        rec.info("server", f"skipped the server/discover probe: a second connection failed ({exc})")
        return
    try:
        if side.session is None:
            return
        with anyio.fail_after(ctx.config.timeouts.call_s):
            result = await side.session.discover()
        rec.info(
            "server",
            "a fresh connection also answers server/discover "
            f"(stateless revisions: {', '.join(result.supported_versions)})",
        )
    except MCPError as exc:
        if exc.code == types.METHOD_NOT_FOUND:
            rec.info(
                "server",
                "server/discover is not implemented; the server speaks the initialize handshake only",
            )
        else:
            rec.info("server", f"server/discover answered JSON-RPC error {exc.code}: {exc.message}")
    except TimeoutError:
        rec.info("server", "server/discover got no answer; the server speaks the initialize handshake only")
    except Exception as exc:
        rec.info("server", f"server/discover could not be used: {type(exc).__name__}: {exc}")
    finally:
        ctx.link.retire(side)


@check(
    "protocol.tools",
    "tools/list and a tools/call happy path",
    "Every listed tool answers one call with valid arguments with a valid, successful result.",
)
async def tools(ctx: CheckContext, rec: Recorder) -> None:
    listing = ctx.inventory.tools
    if listing.error is not None:
        rec.fail("server", f"tools/list failed: {listing.error}")
        return
    for problem in listing.problems:
        rec.fail("server", problem)
    definitions = listing.objects()
    if not definitions and "tools" in ctx.capabilities:
        rec.warn("server", "advertises the tools capability but lists no tools")
    plans = ctx.tool_plans()
    for plan in plans:
        if plan.skip_reason is not None:
            rec.info(f"tool:{plan.name}", plan.skip_reason)
    calls = await ctx.happy_calls()
    for name, call in calls.items():
        subject = f"tool:{name}"
        verdict = call.verdict
        source = call.plan.args.source
        if verdict.kind == "result":
            result = verdict.reply.result or {}
            if not result.get("content") and result.get("structuredContent") is None:
                rec.warn(subject, "returned an empty result: no content and no structuredContent")
            else:
                rec.info(subject, f"answered in {call.latency_s * 1000:.1f} ms ({ARGS_ORIGIN[source]})")
        elif verdict.kind == "tool_error":
            message = (
                f"returned isError for the arguments {_preview(call.plan.call_args)} "
                f"({ARGS_ORIGIN[source]}): "
                f"{verdict.detail}"
            )
            if source == "synthesized":
                rec.warn(
                    subject,
                    f"{message}; these arguments were guessed from the types, so add examples to the schema "
                    "or set [tools.<name>] args",
                )
            else:
                rec.fail(subject, message)
        elif verdict.kind == "invalid":
            rec.fail(subject, f"the happy-path call returned a broken result: {verdict.detail}")
        elif verdict.kind == "closed":
            rec.fail(subject, "the connection closed during the happy-path call (did the server crash?)")
        else:
            rec.fail(subject, f"the happy-path call got {verdict.detail}")
    skipped = sum(1 for plan in plans if plan.skip_reason is not None)
    rec.metrics.update(listed=len(definitions), called=len(calls), skipped=skipped)
    rec.passed(f"{len(definitions)} tools listed, {len(calls)} called, {skipped} not called")


def _preview(args: dict[str, Any], limit: int = 120) -> str:
    text = repr(args)
    return text if len(text) <= limit else text[: limit - 3] + "..."


def _listing_failed(rec: Recorder, listing: Listing | None, method: str) -> bool:
    if listing is None:
        rec.fail("server", f"{method} was not listed")
        return True
    if listing.error is not None:
        rec.fail("server", f"{method} failed: {listing.error}")
        return True
    for problem in listing.problems:
        rec.fail("server", problem)
    return False


@check(
    "protocol.resources",
    "resources/list and resources/read",
    "Every listed resource can be read and returns its own contents; an unknown URI is an error.",
)
async def resources(ctx: CheckContext, rec: Recorder) -> None:
    if "resources" not in ctx.capabilities:
        rec.skip("the server does not advertise resources")
        return
    listing = ctx.inventory.resources
    if _listing_failed(rec, listing, "resources/list") or listing is None:
        return
    connection = await ctx.link.live()
    timeout = ctx.config.timeouts.call_s
    read = 0
    for item in listing.objects()[:MAX_READS]:
        uri = item.get("uri")
        if not isinstance(uri, str) or not uri:
            rec.fail("server", "resources/list returned an entry without a uri")
            continue
        subject = f"resource:{uri}"
        reply = await connection.request("resources/read", {"uri": uri}, timeout=timeout)
        if not reply.ok or reply.result is None:
            rec.fail(subject, f"is listed but cannot be read: {reply.short()}")
            continue
        problems = _read_problems(uri, reply.result, ctx.protocol_version)
        for problem in problems:
            rec.fail(subject, problem)
        if not problems:
            read += 1
    unknown = "mcp-testkit://no-such-resource/0"
    reply = await connection.request("resources/read", {"uri": unknown}, timeout=timeout)
    if reply.ok and (reply.result or {}).get("contents"):
        rec.warn("server", f"reading an unknown URI ({unknown}) returned contents instead of an error")
    elif reply.closed or reply.timed_out:
        rec.fail("server", f"reading an unknown URI got {reply.short()}")
    templates = ctx.inventory.templates
    if templates is not None and templates.error is None:
        rec.info("server", f"{len(templates.items)} resource templates listed")
    rec.passed(f"{len(listing.items)} resources listed, {read} read")


def _read_problems(uri: str, result: dict[str, Any], protocol_version: str) -> list[str]:
    problem = wire_problem("resources/read", protocol_version, result)
    if problem is not None:
        return [f"the resources/read result is not valid: {problem}"]
    contents = result.get("contents")
    if not isinstance(contents, list) or not contents:
        return ["resources/read returned no contents"]
    problems: list[str] = []
    for item in contents:
        if not isinstance(item, dict):
            continue
        if item.get("uri") != uri:
            problems.append(f"returned contents for {item.get('uri')!r} instead of the URI it was asked for")
        blob = item.get("blob")
        if isinstance(blob, str):
            try:
                base64.b64decode(blob, validate=True)
            except (binascii.Error, ValueError):
                problems.append("returned a blob that is not valid base64")
    return problems


@check(
    "protocol.prompts",
    "prompts/list and prompts/get",
    "Every listed prompt renders with its required arguments; an unknown prompt name is an error.",
)
async def prompts(ctx: CheckContext, rec: Recorder) -> None:
    if "prompts" not in ctx.capabilities:
        rec.skip("the server does not advertise prompts")
        return
    listing = ctx.inventory.prompts
    if _listing_failed(rec, listing, "prompts/list") or listing is None:
        return
    connection = await ctx.link.live()
    timeout = ctx.config.timeouts.call_s
    rendered = 0
    for prompt in listing.objects()[:MAX_READS]:
        name = prompt.get("name")
        if not isinstance(name, str) or not name:
            rec.fail("server", "prompts/list returned an entry without a name")
            continue
        subject = f"prompt:{name}"
        declared = as_list(prompt.get("arguments"))
        arguments = {
            a["name"]: "example"
            for a in declared
            if isinstance(a, dict) and a.get("required") and isinstance(a.get("name"), str)
        }
        reply = await connection.request(
            "prompts/get", {"name": name, "arguments": arguments}, timeout=timeout
        )
        if not reply.ok or reply.result is None:
            filled = ", ".join(arguments) or "none"
            rec.fail(
                subject, f"prompts/get failed with its required arguments filled ({filled}): {reply.short()}"
            )
            continue
        problem = wire_problem("prompts/get", ctx.protocol_version, reply.result)
        if problem is not None:
            rec.fail(subject, f"the prompts/get result is not valid: {problem}")
        elif not reply.result.get("messages"):
            rec.fail(subject, "prompts/get returned no messages")
        else:
            rendered += 1
    reply = await connection.request(
        "prompts/get", {"name": "mcp-testkit-no-such-prompt", "arguments": {}}, timeout=timeout
    )
    if reply.ok:
        rec.warn("server", "getting an unknown prompt name succeeded instead of returning an error")
    elif reply.closed or reply.timed_out:
        rec.fail("server", f"getting an unknown prompt name got {reply.short()}")
    rec.passed(f"{len(listing.items)} prompts listed, {rendered} rendered")


@check(
    "protocol.unknown-tool",
    "Error for an unknown tool",
    "Calling a tool that does not exist returns an error (-32602, or isError: true), never a success.",
)
async def unknown_tool(ctx: CheckContext, rec: Recorder) -> None:
    known = {tool.get("name") for tool in ctx.inventory.tools.objects()}
    name = "mcp_testkit_no_such_tool"
    while name in known:
        name += "_x"
    connection = await ctx.link.live()
    reply = await connection.request(
        "tools/call", {"name": name, "arguments": {}}, timeout=ctx.config.timeouts.call_s
    )
    verdict = classify_call(reply, None, ctx.protocol_version)
    if verdict.kind == "closed":
        rec.fail("server", f"calling the unknown tool {name!r} closed the connection (did the server crash?)")
    elif verdict.kind == "timeout":
        rec.fail("server", f"calling the unknown tool {name!r} got {verdict.detail}")
    elif verdict.kind == "rpc_error":
        if reply.code == types.INVALID_PARAMS:
            rec.info("server", f"answers with JSON-RPC error {reply.code}: {reply.message}")
        else:
            rec.warn(
                "server",
                f"answers an unknown tool with JSON-RPC error {reply.code} ({reply.message}); "
                "the specification uses -32602 Invalid params",
            )
    elif verdict.kind == "tool_error":
        rec.info("server", f"answers with isError: true ({verdict.detail[:120]})")
    elif verdict.kind == "invalid":
        rec.fail("server", f"answers an unknown tool with something invalid: {verdict.detail}")
    else:
        rec.fail(
            "server",
            f"calling the unknown tool {name!r} succeeded (isError false, text {verdict.text[:60]!r}), "
            "so a client cannot tell a typo from a real call",
        )
    rec.passed("an unknown tool gets an error")


@check(
    "protocol.timeout",
    "Timeout and cancellation handling",
    "The server keeps answering ping while a call runs, and after the client abandons and cancels a call.",
)
async def timeout_handling(ctx: CheckContext, rec: Recorder) -> None:
    calls = await ctx.happy_calls()
    answered = [c for c in calls.values() if c.verdict.kind in ("result", "tool_error")]
    if not answered:
        rec.skip("no tool answered its happy-path call, so there is no call to time out")
        return
    slowest = max(answered, key=lambda c: c.latency_s)
    fastest = min(answered, key=lambda c: c.latency_s)
    timeouts = ctx.config.timeouts
    ping_ms = timeouts.ping_s * 1000
    name = slowest.plan.name
    subject = f"tool:{name}"
    params = {"name": name, "arguments": slowest.plan.call_args}
    latency_ms = slowest.latency_s * 1000

    # A server that cannot answer ping while a call runs cannot receive a cancellation for that call either.
    connection = await ctx.link.live()
    during: list[Reply] = []
    async with anyio.create_task_group() as tg:

        async def slow_call() -> None:
            await connection.request("tools/call", params, timeout=timeouts.call_s)

        tg.start_soon(slow_call)
        await anyio.sleep(min(0.05, slowest.latency_s / 4))
        during.append(await connection.ping(timeouts.ping_s))
    if during[0].timed_out:
        rec.fail(
            subject,
            f"while {name} ran (about {latency_ms:.0f} ms), ping got no answer within {ping_ms:.0f} ms: "
            "the server stops serving other requests during the call, so a client cannot even cancel it",
        )
    elif not during[0].ok:
        rec.fail(subject, f"ping during a call to {name} got {during[0].short()}")
    else:
        rec.info(subject, f"ping answered in {during[0].elapsed_s * 1000:.1f} ms while {name} was running")

    # Clients give up on slow calls and the SDK sends notifications/cancelled; that must not wedge the server.
    connection = await ctx.link.live()
    deadline = max(0.01, slowest.latency_s / 4)
    abandoned = await connection.request("tools/call", params, timeout=deadline)
    if abandoned.timed_out:
        after = await connection.ping(timeouts.ping_s)
        if after.timed_out:
            rec.fail(
                subject,
                f"after the client gave up on {name} at {deadline * 1000:.0f} ms and sent "
                f"notifications/cancelled, ping got no answer within {ping_ms:.0f} ms",
            )
        elif not after.ok:
            rec.fail(subject, f"after a canceled call to {name}, ping got {after.short()}")
        else:
            rec.info(subject, f"canceled after {deadline * 1000:.0f} ms; ping then answered")
    elif abandoned.closed:
        rec.fail(subject, f"the connection closed when a call to {name} was abandoned")
    else:
        rec.info(
            subject, f"answered within the {deadline * 1000:.0f} ms deadline, so no cancellation was needed"
        )

    # A canceled handler can leave state behind; a later call shows whether it did.
    connection = await ctx.link.live()
    follow = await connection.request(
        "tools/call",
        {"name": fastest.plan.name, "arguments": fastest.plan.call_args},
        timeout=timeouts.call_s,
    )
    verdict = classify_call(follow, fastest.plan.definition, ctx.protocol_version)
    if verdict.kind not in ("result", "tool_error"):
        rec.fail(f"tool:{fastest.plan.name}", f"a follow-up call after the cancellation got {verdict.detail}")
    rec.passed(f"ping answered during and after a canceled call to {name}")


@check(
    "protocol.stdout-hygiene",
    "stdout carries only JSON-RPC",
    "A stdio server writes nothing but JSON-RPC messages to stdout during the whole run.",
    runs_last=True,
)
async def stdout_hygiene(ctx: CheckContext, rec: Recorder) -> None:
    if isinstance(ctx.target, HttpTarget):
        rec.skip("an HTTP server does not use stdout for the protocol")
        return
    if ctx.wire.count:
        samples = ", ".join(repr(sample) for sample in ctx.wire.samples[:3])
        rec.fail(
            "server",
            f"wrote {ctx.wire.count} line(s) to stdout that are not JSON-RPC, such as {samples}; "
            "on stdio, stdout "
            "is the protocol channel, so logs and banners belong on stderr",
        )
    rec.passed("every line on stdout was a JSON-RPC message")
