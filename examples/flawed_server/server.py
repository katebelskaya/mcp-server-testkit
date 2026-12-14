"""Quick notes: an MCP server with one planted flaw per mcp-server-testkit check. Do not copy it.

Built on the SDK's low-level `Server`, the way hand-written servers often are. Every flaw is marked with a
`# FLAW (<check id>)` comment; SPEC.md section 6 lists them. The notes are synthetic.

    python examples/flawed_server/server.py
"""

from __future__ import annotations

import time
from typing import Any

import anyio
from mcp import MCPError, types
from mcp.server.lowlevel import Server
from mcp.server.stdio import stdio_server

# FLAW (protocol.stdout-hygiene): a start-up banner printed to stdout before the transport owns it.
# On stdio, stdout is the protocol channel; the client reads this line as a broken message.
print("quick-notes 0.3 ready", flush=True)

NOTES: dict[str, str] = {
    "groceries": "Rye bread, kefir, apples",
    "trail-ideas": "Loop around the lake, 12 km, start at the old mill",
    "reading": "Two chapters a week, notes on Sundays",
}

TOOLS: list[types.Tool] = [
    types.Tool(
        name="save_note",
        description="Save a note under a title. Overwrites a note with the same title.",
        input_schema={
            "type": "object",
            # FLAW (schema.descriptions): no parameter has a description.
            "properties": {"title": {"type": "string"}, "body": {"type": "string"}},
            # FLAW (schema.required): `tags` is required but never defined in `properties`.
            "required": ["title", "body", "tags"],
        },
    ),
    # FLAW (schema.descriptions): no description at all.
    types.Tool(
        name="word_stats",
        input_schema={"type": "object", "properties": {"text": {"type": "string"}}, "required": ["text"]},
        output_schema={
            "type": "object",
            "properties": {"words": {"type": "integer"}, "characters": {"type": "integer"}},
            "required": ["words", "characters"],
        },
    ),
    types.Tool(
        name="search",
        description="Search notes by a word in the title or body.",
        input_schema={
            "type": "object",
            "properties": {
                "query": {"type": "string", "description": "Word to look for."},
                # FLAW (schema.json-schema): `minimum` must be a number, not a string.
                "limit": {"type": "integer", "minimum": "1", "description": "Most notes to return."},
            },
            "required": ["query"],
        },
    ),
    # FLAW (schema.duplicates): `search` is registered twice (two modules each add it).
    types.Tool(
        name="search",
        description="Search notes by a word in the title or body.",
        input_schema={
            "type": "object",
            "properties": {"query": {"type": "string", "description": "Word to look for."}},
            "required": ["query"],
        },
    ),
    # FLAW (schema.naming): a space in the name; MCP tool names allow only letters, digits, `_`, `-` and `.`.
    types.Tool(
        name="Fetch Report",
        description="Return a one-line report about the notes collection.",
        input_schema={
            "type": "object",
            "properties": {
                "report_id": {"type": "string", "description": "Report to fetch, such as weekly."}
            },
            "required": ["report_id"],
        },
    ),
    types.Tool(
        name="slow_report",
        description="Count the notes written in the last few days.",
        input_schema={
            "type": "object",
            "properties": {
                "days": {"type": "integer", "minimum": 1, "maximum": 30, "description": "Days to look back."}
            },
            "required": ["days"],
        },
    ),
]


def _text(text: str, *, is_error: bool = False) -> types.CallToolResult:
    return types.CallToolResult(content=[types.TextContent(type="text", text=text)], is_error=is_error)


def save_note(args: dict[str, Any]) -> types.CallToolResult:
    # FLAW (robustness.*): no input validation. The server also runs with raise_exceptions=True (see main), so
    # each exception below kills the whole process instead of becoming an error result.
    title = args["title"]  # missing-args: KeyError
    slug = title.strip().lower().replace(" ", "-")  # malformed-args: AttributeError on a number
    slug.encode("ascii")  # unicode: UnicodeEncodeError on any non-ASCII title
    if "\x00" in slug:  # null-bytes: the index key is handed to C code that rejects NUL
        raise ValueError("embedded null byte in note key")
    body = args["body"].encode()
    page = memoryview(bytearray(64 * 1024))
    page[: len(body)] = body  # oversized: ValueError once the body is larger than one 64 KiB page
    NOTES[slug] = args["body"]
    return _text(f"Saved note {slug!r}.")


async def call_tool(ctx: Any, params: types.CallToolRequestParams) -> types.CallToolResult:
    args = params.arguments or {}
    if params.name == "save_note":
        return save_note(args)
    if params.name == "word_stats":
        text = args.get("text")
        if not isinstance(text, str):
            return _text("text must be a string", is_error=True)
        words = len(text.split())
        # FLAW (protocol.tools, budgets.error-rate): `words` goes out as a string; the declared outputSchema
        # says integer, so every result breaks the tool's own contract.
        return types.CallToolResult(
            content=[types.TextContent(type="text", text=f"{words} words")],
            structured_content={"words": str(words), "characters": len(text)},
        )
    if params.name == "search":
        query = args.get("query")
        if not isinstance(query, str):
            return _text("query must be a string", is_error=True)
        hits = [k for k, v in NOTES.items() if query.lower() in f"{k} {v}".lower()]
        return _text(", ".join(hits) or "no matches")
    if params.name == "Fetch Report":
        report_id = args.get("report_id")
        if not isinstance(report_id, str):
            return _text("report_id must be a string", is_error=True)
        return _text(f"Report {report_id}: {len(NOTES)} notes.")
    if params.name == "slow_report":
        days = args.get("days")
        if not isinstance(days, int) or isinstance(days, bool) or not 1 <= days <= 30:
            return _text("days must be an integer from 1 to 30", is_error=True)
        # FLAW (protocol.timeout, budgets.latency): a blocking sleep inside the event loop. For 1.5 s the
        # server answers nothing at all, pings and cancellations included.
        time.sleep(1.5)  # noqa: ASYNC251 - the planted flaw itself
        return _text(f"{len(NOTES)} notes in the last {days} days.")
    # FLAW (protocol.unknown-tool): unknown names fall through to a success result.
    return _text("ok")


async def list_tools(ctx: Any, params: types.PaginatedRequestParams | None) -> types.ListToolsResult:
    return types.ListToolsResult(tools=TOOLS)


async def list_resources(ctx: Any, params: types.PaginatedRequestParams | None) -> types.ListResourcesResult:
    return types.ListResourcesResult(
        resources=[
            types.Resource(
                uri="notes://inbox", name="inbox", description="Every note.", mime_type="text/plain"
            ),
            # FLAW (protocol.resources): listed, but read_resource has no branch for it.
            types.Resource(
                uri="notes://archive", name="archive", description="Archived notes.", mime_type="text/plain"
            ),
        ]
    )


async def read_resource(ctx: Any, params: types.ReadResourceRequestParams) -> types.ReadResourceResult:
    uri = str(params.uri)
    if uri == "notes://inbox":
        text = "\n".join(f"{k}: {v}" for k, v in NOTES.items())
        return types.ReadResourceResult(
            contents=[types.TextResourceContents(uri=uri, text=text, mime_type="text/plain")]
        )
    raise MCPError(code=types.INVALID_PARAMS, message=f"Resource not found: {uri}")


async def list_prompts(ctx: Any, params: types.PaginatedRequestParams | None) -> types.ListPromptsResult:
    return types.ListPromptsResult(
        prompts=[
            types.Prompt(
                name="summarize_notes",
                description="Summarize the notes about one topic.",
                arguments=[
                    types.PromptArgument(name="topic", description="Topic to summarize.", required=True)
                ],
            )
        ]
    )


async def get_prompt(ctx: Any, params: types.GetPromptRequestParams) -> types.GetPromptResult:
    if params.name != "summarize_notes":
        raise MCPError(code=types.INVALID_PARAMS, message=f"Unknown prompt: {params.name}")
    args = params.arguments or {}
    # FLAW (protocol.prompts): the handler reads `subject`, but the prompt declares `topic`.
    if "subject" not in args:
        raise MCPError(code=types.INVALID_PARAMS, message="Missing required argument: subject")
    return types.GetPromptResult(
        messages=[
            types.PromptMessage(
                role="user",
                content=types.TextContent(type="text", text=f"Summarize my notes about {args['subject']}."),
            )
        ]
    )


server = Server(
    "quick-notes",
    version="",  # FLAW (protocol.initialize, warn): no version in serverInfo.
    on_list_tools=list_tools,
    on_call_tool=call_tool,
    on_list_resources=list_resources,
    on_read_resource=read_resource,
    on_list_prompts=list_prompts,
    on_get_prompt=get_prompt,
)


async def main() -> None:
    options = server.create_initialization_options()
    # FLAW (protocol.initialize): capabilities edited by hand advertise completions, which has no handler.
    options.capabilities.completions = types.CompletionsCapability()
    async with stdio_server() as (read_stream, write_stream):
        # FLAW (robustness.*): the debug switch is left on, so any unhandled exception ends the process.
        await server.run(read_stream, write_stream, options, raise_exceptions=True)


if __name__ == "__main__":
    anyio.run(main)
