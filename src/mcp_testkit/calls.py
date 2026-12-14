"""Classifying the answer to one `tools/call`."""

from __future__ import annotations

import re
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any, Literal

from mcp import types
from mcp.types import methods
from pydantic import ValidationError

from mcp_testkit.connection import Reply
from mcp_testkit.schemas import instance_errors

CallKind = Literal["result", "tool_error", "rpc_error", "timeout", "closed", "invalid"]

STACK_TRACE = re.compile(r"Traceback \(most recent call last\)|File \"[^\"]+\", line \d+")


@dataclass
class CallVerdict:
    """How one tools/call went; `contract_only` marks a valid result that breaks the tool's outputSchema."""

    kind: CallKind
    detail: str
    reply: Reply
    text: str = ""
    contract_only: bool = False

    @property
    def answered(self) -> bool:
        return self.kind in ("result", "tool_error", "rpc_error", "invalid")

    @property
    def succeeded(self) -> bool:
        return self.kind == "result"

    def leaks_stack_trace(self) -> bool:
        return bool(STACK_TRACE.search(f"{self.text}\n{self.detail}"))


def classify_call(reply: Reply, tool: Mapping[str, Any] | None, protocol_version: str) -> CallVerdict:
    if reply.closed:
        return CallVerdict("closed", reply.short(), reply)
    if reply.timed_out:
        return CallVerdict("timeout", reply.short(), reply)
    if reply.is_rpc_error:
        return CallVerdict(
            "rpc_error", f"JSON-RPC error {reply.code}: {reply.message}", reply, reply.message or ""
        )
    raw = reply.result or {}
    problem = wire_problem("tools/call", protocol_version, raw)
    if problem is not None:
        return CallVerdict("invalid", f"the answer is not a valid CallToolResult: {problem}", reply)
    try:
        result = types.CallToolResult.model_validate(raw, by_name=False)
    except ValidationError as exc:
        return CallVerdict("invalid", f"the answer is not a valid CallToolResult: {short_error(exc)}", reply)
    text = "\n".join(block.text for block in result.content if isinstance(block, types.TextContent))
    if result.is_error:
        return CallVerdict("tool_error", text.strip()[:300] or "isError: true without text", reply, text)
    output_schema = tool.get("outputSchema") if tool is not None else None
    if isinstance(output_schema, dict):
        if result.structured_content is None:
            return CallVerdict(
                "invalid",
                "it declares an outputSchema but returned no structuredContent",
                reply,
                text,
                contract_only=True,
            )
        errors = instance_errors(result.structured_content, output_schema, limit=1)
        if errors:
            return CallVerdict(
                "invalid",
                f"its structuredContent does not match its outputSchema: {errors[0]}",
                reply,
                text,
                contract_only=True,
            )
    return CallVerdict("result", "ok", reply, text)


def wire_problem(method: str, protocol_version: str, raw: Mapping[str, Any]) -> str | None:
    """Why `raw` is not a valid result of `method` at `protocol_version`, or None."""
    try:
        methods.validate_server_result(method, protocol_version, raw)
    except (KeyError, ValueError) as exc:
        if isinstance(exc, ValidationError):
            return short_error(exc)
        return None  # the SDK has no wire type for this method or revision, so there is nothing to check
    return None


def short_error(exc: ValidationError) -> str:
    parts = []
    for error in exc.errors()[:2]:
        where = ".".join(str(p) for p in error.get("loc", ()) if not str(p).startswith("function-"))
        parts.append(f"{where}: {error.get('msg')}" if where else str(error.get("msg")))
    return "; ".join(parts) or str(exc).splitlines()[0]
