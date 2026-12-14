from __future__ import annotations

from typing import Any

import pytest

from mcp_testkit.calls import classify_call
from mcp_testkit.connection import Reply

VERSION = "2025-11-25"
COUNT_TOOL = {
    "name": "count",
    "inputSchema": {"type": "object"},
    "outputSchema": {"type": "object", "properties": {"n": {"type": "integer"}}, "required": ["n"]},
}


def reply(**fields: Any) -> Reply:
    return Reply("tools/call", 0.01, **fields)


def text(value: str, **extra: Any) -> dict[str, Any]:
    return {"content": [{"type": "text", "text": value}], **extra}


def test_closed_and_timed_out() -> None:
    assert classify_call(reply(closed=True), None, VERSION).kind == "closed"
    verdict = classify_call(reply(timed_out=True, timeout_s=5.0), None, VERSION)
    assert verdict.kind == "timeout"
    assert verdict.detail == "no answer within 5 s"


def test_json_rpc_error() -> None:
    verdict = classify_call(reply(code=-32602, message="Unknown tool: x"), None, VERSION)
    assert verdict.kind == "rpc_error"
    assert verdict.detail == "JSON-RPC error -32602: Unknown tool: x"


def test_tool_error_keeps_its_text() -> None:
    verdict = classify_call(reply(result=text("city not found", isError=True)), None, VERSION)
    assert verdict.kind == "tool_error"
    assert verdict.detail == "city not found"


def test_a_result_without_content_is_invalid() -> None:
    verdict = classify_call(reply(result={"isError": False}), None, VERSION)
    assert verdict.kind == "invalid"
    assert not verdict.contract_only


@pytest.mark.parametrize(
    ("result", "needle"),
    [
        (text("3", structuredContent={"n": "3"}), "does not match its outputSchema"),
        (text("3"), "returned no structuredContent"),
    ],
)
def test_output_schema_breaches_are_contract_only(result: dict[str, Any], needle: str) -> None:
    verdict = classify_call(reply(result=result), COUNT_TOOL, VERSION)
    assert verdict.kind == "invalid"
    assert verdict.contract_only
    assert needle in verdict.detail


def test_a_valid_result() -> None:
    verdict = classify_call(reply(result=text("3", structuredContent={"n": 3})), COUNT_TOOL, VERSION)
    assert verdict.kind == "result"
    assert verdict.succeeded


@pytest.mark.parametrize(
    ("message", "leaks"),
    [
        ('Traceback (most recent call last):\n  File "/srv/app.py", line 4, in run', True),
        ('File "/srv/app.py", line 12', True),
        ("Invalid value for 'city'", False),
    ],
)
def test_stack_trace_detection(message: str, leaks: bool) -> None:
    verdict = classify_call(reply(result=text(message, isError=True)), None, VERSION)
    assert verdict.leaks_stack_trace() is leaks
